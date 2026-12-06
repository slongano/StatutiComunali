"""CLI e coordinamento del modulo di ricerca e download."""

import argparse
import csv
import json
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

import requests
from bs4 import BeautifulSoup

from src.common.logging_config import configure_logging
from src.common.settings import load_settings, resolve_project_path
from src.scraper.downloader import DownloadError, download_document
from src.scraper.http_client import HttpClient, ScraperHTTPError
from src.scraper.metadata import build_document_metadata, extract_page_metadata
from src.scraper.models import Community, CommunityResult, DocumentCandidate
from src.scraper.navigation import NavigationError, SiteNavigator
from src.scraper.pdf_utils import PDFValidationError
from src.scraper.reports import write_reports
from src.scraper.storage import save_document
from src.scraper.text_utils import fold_text, safe_community_slug

LOGGER = logging.getLogger(__name__)


class ScraperError(ValueError):
    """Errore di configurazione o dei dati di ingresso dello scraper."""


def load_communities(csv_path: Path) -> list[Community]:
    """Legge i comuni e verifica la disponibilità degli URL ufficiali."""
    try:
        with csv_path.open(encoding="utf-8-sig", newline="") as csv_file:
            reader = csv.DictReader(csv_file)
            required_columns = {
                "codice_istat",
                "comune",
                "comunita_di_valle",
                "url_sito_ufficiale",
            }
            missing_columns = required_columns - set(reader.fieldnames or [])
            if missing_columns:
                missing = ", ".join(sorted(missing_columns))
                if "url_sito_ufficiale" in missing_columns:
                    raise ScraperError(
                        "La colonna 'url_sito_ufficiale' non è presente nel CSV; "
                        "eseguire prima url_finder."
                    )
                raise ScraperError(f"Colonne mancanti nel CSV: {missing}")

            communities: list[Community] = []
            for line_number, row in enumerate(reader, start=2):
                code = (row.get("codice_istat") or "").strip()
                name = (row.get("comune") or "").strip()
                valley = (row.get("comunita_di_valle") or "").strip()
                official_url = (row.get("url_sito_ufficiale") or "").strip()
                if not all((code, name, valley)):
                    raise ScraperError(
                        f"Riga {line_number}: codice_istat, comune e "
                        "comunita_di_valle sono obbligatori."
                    )
                if not official_url:
                    raise ScraperError(
                        f"Riga {line_number}, comune {name}: URL ufficiale mancante; "
                        "eseguire prima url_finder."
                    )
                try:
                    parsed_url = urlsplit(official_url)
                except ValueError as error:
                    raise ScraperError(
                        f"Riga {line_number}, comune {name}: URL ufficiale non valido."
                    ) from error
                if not parsed_url.scheme or not parsed_url.hostname:
                    raise ScraperError(
                        f"Riga {line_number}, comune {name}: URL ufficiale non valido."
                    )
                slug = safe_community_slug(name)
                if not slug:
                    raise ScraperError(
                        f"Riga {line_number}, comune {name}: slug non valido."
                    )
                communities.append(
                    Community(
                        codice_istat=code,
                        comune=name,
                        comunita_di_valle=valley,
                        url_sito_ufficiale=official_url,
                        slug=slug,
                    )
                )
    except csv.Error as error:
        raise ScraperError(f"CSV non valido in {csv_path}: {error}") from error
    return communities


def run_scraper(
    settings: Mapping[str, Any],
    *,
    dry_run: bool = False,
    continue_after_error: bool = False,
    comune: str | None = None,
    force: bool = False,
    quiet: bool = False,
    session: requests.Session | None = None,
) -> int:
    """Esegue ricerca, download e generazione dei report."""
    paths = _mapping_section(settings, "paths")
    scraper_settings = _mapping_section(settings, "scraper")
    csv_path = resolve_project_path(str(paths["comuni_list"]))
    downloads_dir = resolve_project_path(str(paths["downloads_dir"]))
    reports_dir = resolve_project_path(str(paths["reports_dir"]))
    communities = load_communities(csv_path)
    if comune:
        communities = _select_community(communities, comune)

    client = HttpClient(_mapping_section(settings, "http"), session)
    navigator = SiteNavigator(settings, client)
    results: list[CommunityResult] = []
    exit_code = 0
    error_handler: logging.FileHandler | None = None
    if not dry_run:
        reports_dir.mkdir(parents=True, exist_ok=True)
        error_handler = logging.FileHandler(
            reports_dir / str(scraper_settings["error_log_filename"]),
            encoding="utf-8",
        )
        error_handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        )
        LOGGER.addHandler(error_handler)

    scraper_logger = logging.getLogger("src.scraper")
    previous_log_level = scraper_logger.level
    if quiet:
        scraper_logger.setLevel(logging.WARNING)

    try:
        for community in communities:
            try:
                result = _process_community(
                    community,
                    navigator,
                    client,
                    settings,
                    downloads_dir,
                    dry_run=dry_run,
                    force=force,
                )
            except (
                DownloadError,
                NavigationError,
                PDFValidationError,
                ScraperHTTPError,
                requests.RequestException,
                OSError,
            ) as error:
                result = CommunityResult(community=community, errors=[str(error)])
            results.append(result)

            for error in result.errors:
                LOGGER.error(
                    "Comune %s (%s): %s",
                    community.comune,
                    community.codice_istat,
                    error,
                )
            for error in result.institutional_errors.values():
                LOGGER.error(
                    "Comune %s (%s): errore istituzionale: %s",
                    community.comune,
                    community.codice_istat,
                    error,
                )
            for kind_errors in result.document_errors.values():
                for error in kind_errors:
                    LOGGER.warning(
                        "Comune %s (%s): anomalia del documento: %s",
                        community.comune,
                        community.codice_istat,
                        error,
                    )
            if (
                result.errors or result.institutional_errors or result.document_errors
            ) and not continue_after_error:
                exit_code = 1
                break

        if not dry_run:
            summary = write_reports(
                results,
                reports_dir,
                downloads_dir,
                dict(scraper_settings),
            )
            LOGGER.info(
                "Report scraper generati: %d comuni analizzati, %d statuti e %d regolamenti.",
                summary["comuni_analizzati"],
                summary["statuti_trovati"],
                summary["regolamenti_referendum_trovati"],
            )
    finally:
        if error_handler is not None:
            LOGGER.removeHandler(error_handler)
            error_handler.close()
        client.close()
        if quiet:
            scraper_logger.setLevel(previous_log_level)
    return exit_code


def _process_community(
    community: Community,
    navigator: SiteNavigator,
    client: HttpClient,
    settings: Mapping[str, Any],
    downloads_dir: Path,
    *,
    dry_run: bool,
    force: bool,
) -> CommunityResult:
    """Trova, verifica e archivia i documenti di un comune."""
    scraper_settings = _mapping_section(settings, "scraper")
    candidates = navigator.find_documents(community)
    result = CommunityResult(
        community=community,
        errors=list(navigator.technical_errors),
    )
    found_kinds = {candidate.tipo_documento for candidate in candidates}

    discovery_warnings = scraper_settings.get("discovery_warnings", {})
    if "statuto" in found_kinds and isinstance(discovery_warnings, Mapping):
        discovery_warning = discovery_warnings.get(community.slug)
        if discovery_warning:
            anomaly = str(discovery_warning)
            result.anomalies.append(anomaly)
            LOGGER.warning(
                "Comune %s (%s): %s",
                community.comune,
                community.codice_istat,
                anomaly,
            )

    transparency_configuration_error_added = False
    for candidate in candidates:
        if candidate.tipo_documento == "statuto":
            title = fold_text(candidate.titolo_ufficiale)
            for keyword in scraper_settings.get("statute_warning_keywords", []):
                normalized_keyword = fold_text(str(keyword))
                if normalized_keyword and normalized_keyword in title:
                    anomaly = (
                        "Il titolo del documento segnala una proposta di modifica; "
                        "verificare la vigenza dello statuto: "
                        f"{candidate.pagina_scheda_url}"
                    )
                    result.anomalies.append(anomaly)
                    LOGGER.warning(
                        "Comune %s (%s): %s",
                        community.comune,
                        community.codice_istat,
                        anomaly,
                    )
                    break
        is_in_transparency_section = (
            navigator.document_found_in_transparency_section(candidate)
            or _is_in_transparency_acts_section(candidate.pagina_scheda_url)
        )
        if not is_in_transparency_section:
            try:
                page_html = navigator.get_page_html(candidate.pagina_scheda_url)
            except (NavigationError, requests.RequestException) as error:
                result.errors.append(
                    f"Verifica della scheda {candidate.pagina_scheda_url} "
                    f"non riuscita: {error}"
                )
                page_html = ""
            is_in_transparency_section = _is_in_transparency_acts_section(
                candidate.pagina_scheda_url,
                page_html,
            )
        if (
            not is_in_transparency_section
            and navigator.transparency_section_checked
        ):
            document_label = (
                "Statuto comunale"
                if candidate.tipo_documento == "statuto"
                else "Regolamento su referendum o partecipazione popolare"
            )
            anomaly = (
                f"{document_label} reperito fuori dalla sezione "
                "Amministrazione Trasparente > Disposizioni generali > Atti "
                f"generali (non risulta presente nella sezione): "
                f"{candidate.pagina_scheda_url}"
            )
            result.anomalies.append(anomaly)
            LOGGER.warning(
                "Comune %s (%s): %s",
                community.comune,
                community.codice_istat,
                anomaly,
            )
        elif (
            not is_in_transparency_section
            and not navigator.transparency_section_configured
            and not transparency_configuration_error_added
        ):
            result.errors.append(
                "Verifica della sezione Amministrazione Trasparente > "
                "Disposizioni generali > Atti generali non eseguita: "
                "nessun percorso della sezione è configurato."
            )
            transparency_configuration_error_added = True

    for candidate in candidates:
        try:
            metadata, anomalies = _process_candidate(
                community,
                candidate,
                navigator,
                client,
                downloads_dir,
                scraper_settings,
                dry_run=dry_run,
                force=force,
            )
        except PDFValidationError as error:
            result.document_errors.setdefault(candidate.tipo_documento, []).append(
                f"{candidate.titolo_ufficiale}: PDF non leggibile o non valido: {error}"
            )
            continue
        except (
            DownloadError,
            NavigationError,
            ScraperHTTPError,
            requests.RequestException,
            OSError,
        ) as error:
            result.errors.append(f"{candidate.titolo_ufficiale}: {error}")
            continue

        result.documents.append(metadata)
        for anomaly in anomalies:
            LOGGER.warning(
                "Comune %s (%s), documento %s: %s",
                community.comune,
                community.codice_istat,
                candidate.titolo_ufficiale,
                anomaly,
            )
        if not dry_run:
            LOGGER.info(
                "%s: %s salvato come %s (%s)",
                community.comune,
                candidate.tipo_documento,
                metadata["nome_file"],
                metadata["stato"],
            )

    if (
        "statuto" not in found_kinds
        and "statuto" not in navigator.unverified_document_kinds
    ):
        result.institutional_errors["statuto"] = (
            "Statuto comunale non trovato."
        )
    if (
        "regolamento" not in found_kinds
        and "regolamento" not in navigator.unverified_document_kinds
    ):
        result.institutional_errors["regolamento"] = (
            "Regolamento su referendum o partecipazione popolare non reperibile. "
            "Il mancato rilevamento non dimostra che il regolamento "
            "non esista."
        )
    return result


def _process_candidate(
    community: Community,
    candidate: DocumentCandidate,
    navigator: SiteNavigator,
    client: HttpClient,
    downloads_dir: Path,
    scraper_settings: Mapping[str, Any],
    *,
    dry_run: bool,
    force: bool,
) -> tuple[dict[str, Any], list[str]]:
    """Estrae i metadati e, fuori dal dry-run, scarica un candidato."""
    page_metadata = extract_page_metadata(
        navigator.get_page_html(candidate.pagina_scheda_url)
    )
    if dry_run:
        metadata = build_document_metadata(
            community,
            candidate,
            page_metadata,
            stato="individuato",
        )
        LOGGER.info(
            "Dry-run %s (%s): %s",
            community.comune,
            candidate.tipo_documento,
            json.dumps(metadata, ensure_ascii=False),
        )
        return metadata, []

    downloaded = download_document(candidate, client, scraper_settings)
    metadata = build_document_metadata(
        community,
        candidate,
        page_metadata,
        data_download=datetime.now(UTC).isoformat(),
        hash_sha256=downloaded.hash_sha256,
        lingua_rilevata=downloaded.lingua_rilevata,
        stato="scaricato",
    )
    metadata["file_url"] = downloaded.file_url
    metadata["estensione_file"] = downloaded.file_extension
    metadata["validazione_pdfa"] = downloaded.validazione_pdfa
    metadata["testo_ricercabile"] = downloaded.testo_ricercabile
    metadata["anomalia_testo"] = downloaded.anomalia_testo
    metadata["anomalia_lingua"] = downloaded.anomalia_lingua
    metadata["anomalia_formato"] = downloaded.anomalia_formato
    metadata["anomalia_pdfa"] = downloaded.anomalia_pdfa
    anomalies: list[str] = []
    if downloaded.anomalia_lingua:
        metadata["anomalia"] = downloaded.anomalia_lingua
        anomalies.append(f"Anomalia lingua: {downloaded.anomalia_lingua}")
    if downloaded.anomalia_testo:
        anomalies.append(f"Anomalia leggibilità: {downloaded.anomalia_testo}")
    if downloaded.anomalia_formato:
        anomalies.append(f"Anomalia formato: {downloaded.anomalia_formato}")
    if downloaded.anomalia_pdfa:
        anomalies.append(f"Anomalia PDF/A: {downloaded.anomalia_pdfa}")
    if anomalies:
        metadata["anomalie"] = anomalies
    saved_metadata = save_document(
        downloaded.content,
        metadata,
        downloads_dir,
        scraper_settings,
        force=force,
    )
    return saved_metadata, anomalies


def _select_community(
    communities: list[Community],
    value: str,
) -> list[Community]:
    """Seleziona un comune usando codice ISTAT, nome completo o slug."""
    query = value.strip()
    normalized_query = safe_community_slug(query)
    matches = [
        community
        for community in communities
        if community.codice_istat == query
        or community.comune.casefold() == query.casefold()
        or community.slug == normalized_query
    ]
    if not matches:
        raise ScraperError(f"Nessun comune corrisponde a '{value}'.")
    if len(matches) > 1:
        names = ", ".join(
            f"{community.comune} ({community.codice_istat})" for community in matches
        )
        raise ScraperError(f"Il valore '{value}' è ambiguo: {names}.")
    return matches


def _is_in_transparency_acts_section(
    page_url: str,
    page_html: str = "",
) -> bool:
    """Verifica che la scheda sia nella sezione Atti generali di Trasparenza."""
    path_segments = tuple(
        unquote(segment).casefold()
        for segment in urlsplit(page_url).path.split("/")
        if segment
    )
    expected_segments = (
        "amministrazione-trasparente",
        "disposizioni-generali",
        "atti-generali",
    )
    if any(
        path_segments[index : index + len(expected_segments)] == expected_segments
        for index in range(len(path_segments) - len(expected_segments) + 1)
    ):
        return True

    parsed_url = urlsplit(page_url)
    page_text = " ".join(
        BeautifulSoup(page_html, "html.parser").stripped_strings
    ).casefold()
    query = dict(parse_qsl(parsed_url.query))
    if (
        parsed_url.path.casefold().endswith("trasparenzaamministrativadettaglio.aspx")
        and query.get("CP") == "3"
        and "atti generali" in page_text
    ):
        return True
    return any(
        category in page_text
        for category in (
            "categoria atti generali",
            "categoria atti amministrativi generali",
        )
    )


def _mapping_section(settings: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    """Recupera una sezione YAML e ne verifica il tipo."""
    value = settings.get(name)
    if not isinstance(value, Mapping):
        raise ScraperError(
            f"La sezione '{name}' di settings.yaml deve essere una mappa."
        )
    return value


def build_parser() -> argparse.ArgumentParser:
    """Crea il parser CLI dello scraper."""
    parser = argparse.ArgumentParser(
        description="Ricerca e scarica statuti e regolamenti comunali."
    )
    parser.add_argument(
        "-d",
        "--dry-run",
        action="store_true",
        help="Individua documenti e metadati senza scaricare o scrivere file.",
    )
    parser.add_argument(
        "-c",
        "--continue-after-error",
        action="store_true",
        help="Registra gli errori e prosegue con il comune successivo.",
    )
    parser.add_argument(
        "--comune",
        help="Limita l'esecuzione a codice ISTAT, nome o slug del comune.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Forza il risalvataggio anche se il file ha lo stesso hash.",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Sopprime i messaggi informativi di avanzamento.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Carica la configurazione e avvia il programma CLI."""
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings()
        configure_logging(settings)
        return run_scraper(
            settings,
            dry_run=args.dry_run,
            continue_after_error=args.continue_after_error,
            comune=args.comune,
            force=args.force,
            quiet=args.quiet,
        )
    except (OSError, ScraperError, ValueError) as error:
        LOGGER.error("%s", error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

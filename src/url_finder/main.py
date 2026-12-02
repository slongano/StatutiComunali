"""Comando CLI per la ricerca e la verifica degli URL comunali."""

import argparse
import json
import logging
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import requests

from src.common import configure_logging, load_settings, resolve_project_path

from .csv_file import (
    CHECKPOINT_COLUMN,
    URL_COLUMN,
    CSVStructureError,
    read_communities,
    write_csv_atomic,
)
from .search import search_web_urls
from .slug import candidate_urls, normalize_slug
from .validation import URLValidationError, validate_url

LOGGER = logging.getLogger(__name__)


class URLResolutionError(RuntimeError):
    """URL istituzionale non individuato o non valido."""

    def __init__(self, municipality: str, attempts: list[str], reason: str) -> None:
        self.municipality = municipality
        self.attempts = attempts
        self.reason = reason
        attempted = "; ".join(attempts) if attempts else "(nessun URL)"
        super().__init__(
            f"{municipality}: {reason}. URL tentati: {attempted}"
        )


class URLFinder:
    """Risoluzione URL con tentativi diretti e ricerca web di fallback."""

    def __init__(
        self,
        settings: Mapping[str, Any],
        session: requests.Session,
        search_function: Callable[[str], list[str]] | None = None,
    ) -> None:
        http_settings = settings.get("http")
        finder_settings = settings.get("url_finder")
        if not isinstance(http_settings, Mapping) or not isinstance(
            finder_settings, Mapping
        ):
            raise TypeError("La sezione 'http' di settings.yaml deve essere una mappa.")
        domain_templates = finder_settings.get("domains")
        if not isinstance(domain_templates, Mapping):
            raise TypeError(
                "La sezione 'url_finder.domains' di settings.yaml deve essere una mappa."
            )
        valid_templates = {
            key: value
            for key, value in domain_templates.items()
            if isinstance(key, str) and isinstance(value, str)
        }
        allowed_schemes = http_settings["allowed_url_schemes"]
        preferred_suffixes = finder_settings["preferred_search_domain_suffixes"]
        strict_municipality_names = finder_settings.get(
            "strict_municipality_names", []
        )
        if (
            len(valid_templates) != len(domain_templates)
            or not isinstance(allowed_schemes, list)
            or not all(isinstance(scheme, str) for scheme in allowed_schemes)
            or not isinstance(preferred_suffixes, list)
            or not all(isinstance(suffix, str) for suffix in preferred_suffixes)
            or not isinstance(strict_municipality_names, list)
            or not all(isinstance(name, str) for name in strict_municipality_names)
        ):
            raise TypeError("Configurazione URL non valida in settings.yaml.")
        self._session = session
        self._search_function = search_function
        self._domain_templates: Mapping[str, str] = valid_templates
        self._timeout = float(http_settings["request_timeout_sec"])
        self._user_agent = str(http_settings["user_agent"])
        self._request_delay = float(http_settings["delay_between_requests_sec"])
        self._allowed_schemes: list[str] = allowed_schemes
        self._search_max_results = int(finder_settings["search_max_results"])
        self._preferred_search_domain_suffixes: list[str] = preferred_suffixes
        self._strict_municipality_names = {
            normalize_slug(name) for name in strict_municipality_names
        }
        self._last_request: float | None = None

    def _wait_for_request(self) -> None:
        if self._last_request is not None:
            elapsed = time.monotonic() - self._last_request
            time.sleep(max(0.0, self._request_delay - elapsed))
        self._last_request = time.monotonic()

    def _validate(self, url: str, municipality: str) -> str:
        self._wait_for_request()
        return validate_url(
            url,
            municipality,
            self._session,
            self._timeout,
            self._user_agent,
            self._allowed_schemes,
            require_full_name=(
                normalize_slug(municipality) in self._strict_municipality_names
            ),
        )

    def resolve(self, municipality: str, existing_url: str = "") -> str:
        """Valida un URL presente oppure trova il primo candidato valido."""
        attempts: list[str] = []
        failure_reasons: list[str] = []
        if existing_url.strip():
            url = existing_url.strip()
            attempts.append(url)
            try:
                return self._validate(url, municipality)
            except URLValidationError as error:
                failure_reasons.append(f"URL esistente non valido: {error}")

        for url in candidate_urls(municipality, self._domain_templates):
            attempts.append(url)
            try:
                return self._validate(url, municipality)
            except URLValidationError as error:
                failure_reasons.append(str(error))

        try:
            self._wait_for_request()
            if self._search_function is None:
                search_urls = search_web_urls(
                    municipality,
                    max_results=self._search_max_results,
                    preferred_domain_suffixes=self._preferred_search_domain_suffixes,
                    allowed_schemes=self._allowed_schemes,
                )
            else:
                search_urls = self._search_function(municipality)
        except RuntimeError as error:
            failure_reasons.append(f"ricerca web di fallback non riuscita: {error}")
            raise URLResolutionError(
                municipality,
                attempts,
                "; ".join(failure_reasons),
            ) from error

        for url in search_urls:
            if url in attempts:
                continue
            attempts.append(url)
            try:
                return self._validate(url, municipality)
            except URLValidationError as error:
                failure_reasons.append(str(error))
        if not search_urls:
            failure_reasons.append("la ricerca web non ha restituito risultati")
        raise URLResolutionError(
            municipality,
            attempts,
            "; ".join(failure_reasons)
            or "nessun sito candidato ha superato la validazione",
        )


def _partial_is_recent(partial_path: Path, max_age_hours: float) -> bool:
    """Controlla se il checkpoint esistente rientra nella soglia configurata."""
    age_hours = (time.time() - partial_path.stat().st_mtime) / 3600
    return age_hours <= max_age_hours


def _append_error(
    error_log_path: Path,
    codice_istat: str,
    municipality: str,
    error: URLResolutionError,
) -> None:
    """Aggiunge una riga di errore strutturata al report testuale."""
    error_log_path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "timestamp": datetime.now(UTC).isoformat(),
        "codice_istat": codice_istat,
        "comune": municipality,
        "url_tentati": error.attempts,
        "motivo": error.reason,
    }
    with error_log_path.open("a", encoding="utf-8") as error_log:
        error_log.write(json.dumps(record, ensure_ascii=False) + "\n")


def run_url_finder(
    settings: Mapping[str, Any],
    dry_run: bool = False,
    continue_after_error: bool = False,
    session: requests.Session | None = None,
    search_function: Callable[[str], list[str]] | None = None,
) -> int:
    """Esegue lettura, validazione, checkpoint e aggiornamento atomico del CSV."""
    paths = settings.get("paths")
    finder_settings = settings.get("url_finder")
    if not isinstance(paths, Mapping) or not isinstance(finder_settings, Mapping):
        raise TypeError("Le sezioni 'paths' e 'url_finder' devono essere mappe.")

    csv_path = resolve_project_path(str(paths["comuni_list"]))
    partial_path = Path(f"{csv_path}.partial")
    max_age_hours = float(finder_settings["partial_max_age_hours"])
    use_partial = partial_path.is_file() and _partial_is_recent(
        partial_path, max_age_hours
    )
    source_path = partial_path if use_partial else csv_path
    if use_partial:
        LOGGER.info("Ripresa del checkpoint recente: %s", partial_path)
    elif partial_path.exists():
        LOGGER.warning("Checkpoint scaduto, ripartenza da %s", csv_path)

    rows, fieldnames = read_communities(source_path)
    if CHECKPOINT_COLUMN in fieldnames and not use_partial:
        raise CSVStructureError(
            f"La colonna riservata '{CHECKPOINT_COLUMN}' non può essere presente nel CSV."
        )
    if CHECKPOINT_COLUMN not in fieldnames:
        fieldnames.append(CHECKPOINT_COLUMN)
        for row in rows:
            row[CHECKPOINT_COLUMN] = ""

    http_session = session or requests.Session()
    finder = URLFinder(settings, http_session, search_function)
    error_log_path = resolve_project_path(
        Path(str(paths["reports_dir"])) / str(finder_settings["error_log_filename"])
    )

    resolved_count = 0
    failed_count = 0
    for row in rows:
        if row.get(CHECKPOINT_COLUMN) == "1":
            continue
        municipality = row["comune"]
        try:
            row[URL_COLUMN] = finder.resolve(municipality, row.get(URL_COLUMN, ""))
            resolved_count += 1
            LOGGER.info("%s: URL valido %s", municipality, row[URL_COLUMN])
        except URLResolutionError as error:
            failed_count += 1
            row[URL_COLUMN] = ""
            LOGGER.error("%s", error)
            if not continue_after_error:
                return 1
            if not dry_run:
                _append_error(
                    error_log_path,
                    row["codice_istat"],
                    municipality,
                    error,
                )
        row[CHECKPOINT_COLUMN] = "1"
        if not dry_run:
            write_csv_atomic(partial_path, rows, fieldnames)

    LOGGER.info(
        "Elaborazione conclusa: %d URL validi, %d comuni non risolti%s",
        resolved_count,
        failed_count,
        " (dry-run: nessun file modificato)" if dry_run else "",
    )
    if dry_run:
        return 0

    output_fieldnames = [name for name in fieldnames if name != CHECKPOINT_COLUMN]
    output_rows = [
        {key: value for key, value in row.items() if key != CHECKPOINT_COLUMN}
        for row in rows
    ]
    write_csv_atomic(csv_path, output_rows, output_fieldnames)
    partial_path.unlink(missing_ok=True)
    return 0


def build_argument_parser() -> argparse.ArgumentParser:
    """Crea il parser CLI del modulo."""
    parser = argparse.ArgumentParser(
        description="Verifica e ricerca gli URL istituzionali dei comuni."
    )
    parser.add_argument(
        "-d",
        "--dry-run",
        action="store_true",
        help="esegue i controlli senza modificare o creare file",
    )
    parser.add_argument(
        "-c",
        "--continue-after-error",
        action="store_true",
        help="registra gli errori dei singoli comuni e prosegue",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Avvia il modulo da riga di comando."""
    args = build_argument_parser().parse_args(argv)
    try:
        settings = load_settings()
        configure_logging(settings)
        with requests.Session() as session:
            return run_url_finder(
                settings,
                dry_run=args.dry_run,
                continue_after_error=args.continue_after_error,
                session=session,
            )
    except (OSError, RuntimeError, TypeError, ValueError) as error:
        LOGGER.error("%s", error)
        return 1
    except KeyError as error:
        LOGGER.error("Impostazione obbligatoria mancante: %s", error.args[0])
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

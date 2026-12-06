"""Download e verifica dei documenti individuati."""

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlsplit

from src.scraper.http_client import HttpClient
from src.scraper.models import DocumentCandidate
from src.scraper.pdf_utils import analyze_pdf_text, validate_pdfa


class DownloadError(RuntimeError):
    """Errore durante il download o la verifica di un documento."""


@dataclass(frozen=True)
class DownloadedDocument:
    """Contenuto verificato e informazioni calcolate sul file scaricato."""

    content: bytes
    file_url: str
    file_extension: str
    lingua_rilevata: str
    hash_sha256: str
    anomalia_lingua: str | None
    validazione_pdfa: str
    anomalia_pdfa: str | None
    anomalia_formato: str | None
    testo_ricercabile: bool | None
    anomalia_testo: str | None


def download_document(
    candidate: DocumentCandidate,
    client: HttpClient,
    scraper_settings: Mapping[str, Any],
) -> DownloadedDocument:
    """Scarica il documento originale e ne verifica formato, lingua e PDF/A."""
    response = client.get(candidate.file_url)
    if int(response.status_code) >= 400:
        raise DownloadError(
            f"HTTP {response.status_code} scaricando {candidate.file_url}"
        )
    content = bytes(response.content)
    if not content:
        raise DownloadError(f"Il documento è vuoto: {candidate.file_url}")

    final_url = str(response.url or candidate.file_url)
    extension = _output_extension(
        final_url,
        response.headers,
        scraper_settings,
    )
    if extension in {".doc", ".docx"}:
        language, language_anomaly = "it", None
        pdfa_status = "non_applicabile"
        pdfa_anomaly = None
        format_anomaly = (
            f"Documento non PDF ({extension}): impossibile verificarne la "
            "conformità PDF/A."
        )
        searchable_text = None
        text_anomaly = None
    else:
        text_analysis = analyze_pdf_text(content, scraper_settings)
        language = text_analysis.lingua_rilevata
        language_anomaly = text_analysis.anomalia_lingua
        pdfa_status, pdfa_anomaly = validate_pdfa(content, scraper_settings)
        format_anomaly = None
        searchable_text = text_analysis.has_searchable_text
        text_anomaly = (
            None
            if searchable_text
            else (
                "Il PDF non contiene testo estraibile; potrebbe essere una "
                "scansione senza OCR."
            )
        )
    return DownloadedDocument(
        content=content,
        file_url=final_url,
        file_extension=extension,
        lingua_rilevata=language,
        hash_sha256=hashlib.sha256(content).hexdigest(),
        anomalia_lingua=language_anomaly,
        validazione_pdfa=pdfa_status,
        anomalia_pdfa=pdfa_anomaly,
        anomalia_formato=format_anomaly,
        testo_ricercabile=searchable_text,
        anomalia_testo=text_anomaly,
    )


def _output_extension(
    url: str,
    headers: Mapping[str, Any],
    settings: Mapping[str, Any],
) -> str:
    """Riconosce i documenti firmati dall'URL o dal nome HTTP."""
    disposition = str(headers.get("Content-Disposition", ""))
    filename_match = re.search(
        r"""filename\*?=(?:UTF-8''|")?([^";]+)""",
        disposition,
        re.IGNORECASE,
    )
    original_name = unquote(filename_match.group(1)).strip() if filename_match else ""
    url_path = urlsplit(url).path.casefold()
    original_path = original_name.casefold()
    content_type = str(headers.get("Content-Type", "")).split(";", maxsplit=1)[
        0
    ].strip().casefold()
    if url_path.endswith(".p7m") or original_path.endswith(".p7m"):
        return str(settings["signed_pdf_extension"])
    if (
        url_path.endswith(".docx")
        or original_path.endswith(".docx")
        or content_type
        == "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    ):
        return ".docx"
    if (
        url_path.endswith(".doc")
        or original_path.endswith(".doc")
        or content_type == "application/msword"
    ):
        return ".doc"
    return str(settings["pdf_extension"])

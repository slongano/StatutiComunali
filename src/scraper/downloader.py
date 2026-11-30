"""Download e verifica dei documenti individuati."""

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlsplit

from src.scraper.http_client import HttpClient
from src.scraper.models import DocumentCandidate
from src.scraper.pdf_utils import detect_pdf_language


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


def download_document(
    candidate: DocumentCandidate,
    client: HttpClient,
    scraper_settings: Mapping[str, Any],
) -> DownloadedDocument:
    """Scarica un PDF, ne verifica la leggibilità e ne calcola l'hash."""
    response = client.get(candidate.file_url)
    if int(response.status_code) >= 400:
        raise DownloadError(
            f"HTTP {response.status_code} scaricando {candidate.file_url}"
        )
    content = bytes(response.content)
    if not content:
        raise DownloadError(f"Il documento è vuoto: {candidate.file_url}")

    language, anomaly = detect_pdf_language(content, scraper_settings)
    final_url = str(response.url or candidate.file_url)
    extension = _output_extension(
        final_url,
        response.headers,
        scraper_settings,
    )
    return DownloadedDocument(
        content=content,
        file_url=final_url,
        file_extension=extension,
        lingua_rilevata=language,
        hash_sha256=hashlib.sha256(content).hexdigest(),
        anomalia_lingua=anomaly,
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
    if url_path.endswith(".p7m") or original_name.casefold().endswith(".p7m"):
        return str(settings["signed_pdf_extension"])
    return str(settings["pdf_extension"])

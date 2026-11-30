"""Validazione dei PDF e classificazione della lingua del documento."""

from collections.abc import Mapping
from io import BytesIO
from typing import Any

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from src.scraper.text_utils import fold_text


class PDFValidationError(ValueError):
    """Il contenuto scaricato non è un PDF leggibile."""


def detect_pdf_language(
    content: bytes,
    settings: Mapping[str, Any],
) -> tuple[str, str | None]:
    """Valida il PDF e classifica il testo iniziale come italiano/tedesco."""
    pdf_content = _extract_pdf_payload(content)
    try:
        reader = PdfReader(BytesIO(pdf_content), strict=False)
        if not reader.pages:
            raise PDFValidationError("Il PDF non contiene pagine.")
        page_limit = int(settings.get("max_pdf_pages_for_language_check", 3))
        extracted_text = "\n".join(
            reader.pages[index].extract_text() or ""
            for index in range(min(len(reader.pages), page_limit))
        )
    except (PdfReadError, EOFError, ValueError) as error:
        if isinstance(error, PDFValidationError):
            raise
        raise PDFValidationError(f"PDF non leggibile: {error}") from error

    return classify_language(extracted_text, settings)


def classify_language(
    text: str,
    settings: Mapping[str, Any],
) -> tuple[str, str | None]:
    """Determina la lingua usando termini caratteristici configurabili."""
    normalized_text = fold_text(text)
    italian_markers = settings.get("italian_language_markers", [])
    german_markers = settings.get("german_language_markers", [])
    has_italian = any(
        fold_text(str(marker)) in normalized_text for marker in italian_markers
    )
    has_german = any(
        fold_text(str(marker)) in normalized_text for marker in german_markers
    )

    if has_italian and has_german:
        return "bilingue_it_de", None
    if has_german:
        return (
            "de",
            "Documento rilevato solo in tedesco; non è stata rilevata la versione italiana.",
        )
    if has_italian:
        return "it", None
    return "it", "Lingua non determinabile dal testo iniziale del PDF."


def _extract_pdf_payload(content: bytes) -> bytes:
    """Estrae il contenuto PDF anche da file firmati con involucro P7M."""
    start = content.find(b"%PDF-")
    if start < 0:
        raise PDFValidationError("Il contenuto scaricato non presenta una firma PDF.")
    end = content.rfind(b"%%EOF")
    pdf_content = (
        content[start : end + len(b"%%EOF")] if end >= start else content[start:]
    )
    try:
        reader = PdfReader(BytesIO(pdf_content), strict=False)
        if not reader.pages:
            raise PDFValidationError("Il PDF non contiene pagine.")
    except (PdfReadError, EOFError, ValueError) as error:
        if isinstance(error, PDFValidationError):
            raise
        raise PDFValidationError(f"PDF non valido: {error}") from error
    return pdf_content

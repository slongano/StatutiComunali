"""Validazione dei PDF e classificazione della lingua del documento."""

import shutil
import subprocess
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Literal
from xml.etree import ElementTree

from pypdf import PdfReader
from pypdf.errors import PdfReadError

from src.scraper.text_utils import fold_text

PDFAVerificationStatus = Literal["conforme", "non_conforme", "non_verificabile"]


@dataclass(frozen=True)
class PDFTextAnalysis:
    """Esito dell'estrazione del testo e del riconoscimento linguistico."""

    lingua_rilevata: str
    anomalia_lingua: str | None
    has_searchable_text: bool


class PDFValidationError(ValueError):
    """Il contenuto scaricato non è un PDF leggibile."""


def validate_pdfa(
    content: bytes,
    settings: Mapping[str, Any],
) -> tuple[PDFAVerificationStatus, str | None]:
    """Valida il PDF/A con veraPDF e restituisce lo stato e un eventuale warning."""
    command = str(settings.get("pdfa_validator_command", "verapdf"))
    executable = shutil.which(command)
    if executable is None:
        return (
            "non_verificabile",
            f"veraPDF non disponibile: comando '{command}' non trovato nel PATH.",
        )

    pdf_content = _extract_pdf_payload(content)
    timeout = int(settings.get("pdfa_validation_timeout_sec", 60))
    with tempfile.TemporaryDirectory(prefix="statuti-pdfa-") as temp_dir:
        pdf_path = Path(temp_dir) / "document.pdf"
        pdf_path.write_bytes(pdf_content)
        try:
            result = subprocess.run(
                [
                    executable,
                    "--format",
                    "xml",
                    "--flavour",
                    "0",
                    "--loglevel",
                    "0",
                    str(pdf_path),
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return (
                "non_verificabile",
                f"veraPDF ha superato il timeout di {timeout} secondi.",
            )
        except OSError as error:
            return (
                "non_verificabile",
                f"Impossibile eseguire veraPDF: {error}",
            )

    try:
        report = ElementTree.fromstring(result.stdout)
    except ElementTree.ParseError:
        detail = result.stderr.strip() or f"codice di uscita {result.returncode}"
        return (
            "non_verificabile",
            f"veraPDF non ha prodotto un report interpretabile: {detail}",
        )

    validation_reports = [
        element
        for element in report.iter()
        if element.tag.rsplit("}", maxsplit=1)[-1] == "validationReport"
    ]
    if not validation_reports:
        return (
            "non_verificabile",
            "veraPDF non ha restituito un esito di conformità PDF/A.",
        )

    non_compliant_reports = [
        validation_report
        for validation_report in validation_reports
        if validation_report.get("isCompliant") == "false"
    ]
    if not non_compliant_reports and all(
        validation_report.get("isCompliant") == "true"
        for validation_report in validation_reports
    ):
        return "conforme", None

    if non_compliant_reports:
        failures: list[str] = []
        for validation_report in non_compliant_reports:
            profile = validation_report.get("profileName", "profilo non specificato")
            details = next(
                (
                    element
                    for element in validation_report
                    if element.tag.rsplit("}", maxsplit=1)[-1] == "details"
                ),
                None,
            )
            failed_rules = details.get("failedRules") if details is not None else None
            rule_summary = (
                f"; regole non superate: {failed_rules}"
                if failed_rules is not None
                else ""
            )
            failures.append(f"{profile}{rule_summary}")
        return (
            "non_conforme",
            "PDF non conforme a PDF/A secondo veraPDF ("
            + "; ".join(failures)
            + ").",
        )
    profiles = ", ".join(
        validation_report.get("profileName", "profilo non specificato")
        for validation_report in validation_reports
    )
    return (
        "non_verificabile",
        (
            "veraPDF non ha indicato se il documento è conforme ai profili: "
            f"{profiles}."
        ),
    )


def detect_pdf_language(
    content: bytes,
    settings: Mapping[str, Any],
) -> tuple[str, str | None]:
    """Valida il PDF e classifica il testo iniziale come italiano/tedesco."""
    analysis = analyze_pdf_text(content, settings)
    return analysis.lingua_rilevata, analysis.anomalia_lingua


def analyze_pdf_text(
    content: bytes,
    settings: Mapping[str, Any],
) -> PDFTextAnalysis:
    """Classifica la lingua e controlla se il PDF contiene testo estraibile."""
    pdf_content = _extract_pdf_payload(content)
    try:
        reader = PdfReader(BytesIO(pdf_content), strict=False)
        if not reader.pages:
            raise PDFValidationError("Il PDF non contiene pagine.")
        page_limit = int(settings.get("max_pdf_pages_for_language_check", 3))
        language_text: list[str] = []
        has_searchable_text = False
        for index, page in enumerate(reader.pages):
            page_text = page.extract_text() or ""
            if page_text.strip():
                has_searchable_text = True
            if index < page_limit:
                language_text.append(page_text)
    except (PdfReadError, EOFError, ValueError) as error:
        if isinstance(error, PDFValidationError):
            raise
        raise PDFValidationError(f"PDF non leggibile: {error}") from error

    language, language_anomaly = classify_language("\n".join(language_text), settings)
    return PDFTextAnalysis(
        lingua_rilevata=language,
        anomalia_lingua=language_anomaly,
        has_searchable_text=has_searchable_text,
    )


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
    return "it", None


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

"""Estrazione di metadati dalle pagine HTML dei documenti."""

import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from bs4 import BeautifulSoup

from src.scraper.models import Community, DocumentCandidate

_DATE_PATTERN = (
    r"(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}[./-]\d{1,2}[./-]\d{2,4}"
    r"|\d{1,2}\s+(?:gennaio|febbraio|marzo|aprile|maggio|giugno|luglio|"
    r"agosto|settembre|ottobre|novembre|dicembre|januar|februar|märz|"
    r"maerz|april|mai|juni|juli|august|september|oktober|november|"
    r"dezember)\s+\d{4})"
)
_MODIFICATION_LABELS = (
    "ultima modifica",
    "ultimo aggiornamento",
    "aggiornato il",
    "data di pubblicazione",
    "pubblicato il",
    "last modified",
    "zuletzt geandert",
    "letzte anderung",
    "aktualisiert am",
    "stand",
)
_APPROVAL_PATTERN = re.compile(
    r"\b(?:deliberazione|delibera|del\.|beschluss|ratsbeschluss)\b"
    r"[^;\n]{0,220}?(?=\.\s+(?:[A-ZÀ-Þ]|$)|[;\n]|$)",
    re.IGNORECASE,
)


def extract_page_metadata(html: str) -> dict[str, str | None]:
    """Estrae data di aggiornamento ed estremi di approvazione dall'HTML."""
    soup = BeautifulSoup(html, "html.parser")
    last_modified: str | None = None
    for selector in (
        'meta[property="article:modified_time"]',
        'meta[name="last-modified"]',
        'meta[name="dcterms.modified"]',
        "time[datetime]",
    ):
        element = soup.select_one(selector)
        if element is not None:
            value = element.get("content", element.get("datetime"))
            if isinstance(value, str) and value.strip():
                last_modified = value.strip()
                break

    text = " ".join(soup.stripped_strings)
    if last_modified is None:
        for label in _MODIFICATION_LABELS:
            match = re.search(
                rf"{re.escape(label)}\s*[:\-]?\s*({_DATE_PATTERN})",
                text,
                re.IGNORECASE,
            )
            if match:
                last_modified = _normalize_date(match.group(1))
                break

    approval_match = _APPROVAL_PATTERN.search(text)
    approval_details = (
        re.sub(r"\s+", " ", approval_match.group(0)).strip(" :,-.")
        if approval_match
        else None
    )
    return {
        "data_ultima_modifica_pagina": last_modified,
        "estremi_approvazione": approval_details,
    }


def build_document_metadata(
    community: Community,
    candidate: DocumentCandidate,
    page_metadata: Mapping[str, str | None],
    *,
    data_download: str | None = None,
    hash_sha256: str | None = None,
    lingua_rilevata: str | None = None,
    stato: str = "individuato",
    nome_file: str | None = None,
) -> dict[str, Any]:
    """Compone il dizionario dei metadati persistito accanto al documento."""
    return {
        "codice_istat": community.codice_istat,
        "comune": community.comune,
        "comunita_di_valle": community.comunita_di_valle,
        "slug": community.slug,
        "tipo_documento": candidate.tipo_documento,
        "titolo_ufficiale": candidate.titolo_ufficiale,
        "pagina_scheda_url": candidate.pagina_scheda_url,
        "file_url": candidate.file_url,
        "data_ultima_modifica_pagina": page_metadata.get("data_ultima_modifica_pagina"),
        "estremi_approvazione": page_metadata.get("estremi_approvazione"),
        "lingua_rilevata": lingua_rilevata,
        "data_download": data_download,
        "hash_sha256": hash_sha256,
        "stato": stato,
        "nome_file": nome_file,
    }


def _normalize_date(value: str) -> str:
    """Uniforma le date numeriche riconosciute mantenendo quelle testuali."""
    value = value.strip()
    for pattern in ("%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(value, pattern).date().isoformat()
        except ValueError:
            continue
    return value

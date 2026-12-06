"""Modelli dati del modulo di ricerca e download."""

from dataclasses import dataclass, field
from typing import Any, Literal

DocumentKind = Literal["statuto", "regolamento"]


@dataclass(frozen=True)
class Community:
    """Comune letto dall'elenco sorgente."""

    codice_istat: str
    comune: str
    comunita_di_valle: str
    url_sito_ufficiale: str
    slug: str


@dataclass(frozen=True)
class DocumentCandidate:
    """Riferimento a un documento individuato sul portale comunale."""

    tipo_documento: DocumentKind
    titolo_ufficiale: str
    pagina_scheda_url: str
    file_url: str


@dataclass
class CommunityResult:
    """Esito di elaborazione di un singolo comune."""

    community: Community
    documents: list[dict[str, Any]] = field(default_factory=list)
    institutional_errors: dict[DocumentKind, str] = field(default_factory=dict)
    document_errors: dict[DocumentKind, list[str]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    anomalies: list[str] = field(default_factory=list)

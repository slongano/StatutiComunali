"""Utility testuali condivise dal modulo scraper."""

import re
import unicodedata

from src.common import normalize_slug


def fold_text(value: str) -> str:
    """Normalizza il testo per confronti indipendenti da maiuscole e accenti."""
    decomposed = unicodedata.normalize("NFKD", value).casefold()
    return "".join(
        character for character in decomposed if not unicodedata.combining(character)
    )


def safe_community_slug(name: str) -> str:
    """Riutilizza la normalizzazione degli slug e rimuove caratteri non sicuri."""
    normalized = normalize_slug(name)
    return re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")

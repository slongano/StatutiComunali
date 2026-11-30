"""Normalizzazione condivisa degli slug."""

import unicodedata

_REMOVED_PUNCTUATION = frozenset("'’‘ʼ`-‐‑‒–—")


def normalize_slug(value: str) -> str:
    """Normalizza un nome eliminando accenti, spazi, apostrofi e trattini."""
    decomposed = unicodedata.normalize("NFKD", value).casefold()
    return "".join(
        character
        for character in decomposed
        if not unicodedata.combining(character)
        and not character.isspace()
        and character not in _REMOVED_PUNCTUATION
    )

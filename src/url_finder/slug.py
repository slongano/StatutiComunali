"""Normalizzazione dei nomi e generazione dei domini comunali candidati."""

import re
import unicodedata
from collections.abc import Mapping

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


def municipality_names(name: str) -> list[str]:
    """Restituisce il nome completo e gli eventuali alias separati da trattino."""
    parts = [part.strip() for part in name.split("-") if part.strip()]
    return list(dict.fromkeys([name.strip(), *parts]))


def municipality_slugs(name: str) -> list[str]:
    """Genera slug completi e fallback abbreviati, preservandone l'ordine."""
    slugs = [normalize_slug(name)]
    if "-" in name:
        slugs.append(normalize_slug(name.split("-", maxsplit=1)[0].strip()))
    components = [
        component
        for component in re.split(r"[\s-]+", name.strip())
        if component
    ]
    if len(components) > 1:
        slugs.append("-".join(normalize_slug(component) for component in components))
    words = name.split()
    slugs.extend(
        normalize_slug(" ".join(words[:word_count]))
        for word_count in range(len(words) - 1, 0, -1)
    )
    if len(components) > 1 and "-" not in name:
        slugs.append(normalize_slug(components[-1]))
    return list(dict.fromkeys(slug for slug in slugs if slug))


def candidate_urls(name: str, domain_templates: Mapping[str, str]) -> list[str]:
    """Genera in ordine i domini istituzionali previsti per un comune."""
    slug_candidates = municipality_slugs(name)
    primary_slug = normalize_slug(name.split("-", maxsplit=1)[0].strip())
    if primary_slug in {"trento", "bolzano"}:
        return [domain_templates["capital"].format(slug=primary_slug)]

    candidates = [
        domain_templates["trentino"].format(slug=slug)
        for slug in slug_candidates
    ]
    full_slug = slug_candidates[0]
    candidates.append(
        domain_templates["south_tyrol_italian"].format(slug=full_slug)
    )
    aliases = [part.strip() for part in name.split("-", maxsplit=1)[1:] if part.strip()]
    if not aliases:
        aliases = [name]
    candidates.extend(
        domain_templates["south_tyrol_german"].format(slug=normalize_slug(alias))
        for alias in aliases
    )
    candidates.append(domain_templates["historical"].format(slug=full_slug))
    return list(dict.fromkeys(candidates))

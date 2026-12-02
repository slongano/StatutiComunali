"""Validazione HTTP e del contenuto dei siti comunali."""

from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from .slug import municipality_names, normalize_slug


class URLValidationError(ValueError):
    """Errore di raggiungibilità o pertinenza di un URL comunale."""


_INSTITUTIONAL_INDICATORS = (
    "comune di",
    "gemeinde",
    "amministrazione trasparente",
    "albo pretorio",
    "p.iva",
    "c.f.",
)


def validate_html_content(
    html: str,
    names: list[str],
    require_full_name: bool = False,
) -> bool:
    """Verifica che l'HTML riporti il nome comunale e un indicatore istituzionale."""
    soup = BeautifulSoup(html, "html.parser")
    text = soup.get_text(" ", strip=True)
    normalized_text = normalize_slug(text)
    name_text = text
    if require_full_name:
        identity_elements = [soup.title, soup.find("h1"), soup.find("h2")]
        name_text = " ".join(
            element.get_text(" ", strip=True)
            for element in identity_elements
            if element is not None
        )
    normalized_name_text = normalize_slug(name_text)
    name_found = any(
        normalize_slug(name) in normalized_name_text
        for name in names
        if normalize_slug(name)
    )
    indicator_found = any(
        normalize_slug(indicator) in normalized_text
        for indicator in _INSTITUTIONAL_INDICATORS
    )
    return name_found and indicator_found


def validate_url(
    url: str,
    municipality: str,
    session: requests.Session,
    timeout: float,
    user_agent: str,
    allowed_schemes: list[str],
    require_full_name: bool = False,
) -> str:
    """Verifica URL, risposta HTTP e pertinenza; restituisce l'URL finale."""
    try:
        parsed_url = urlparse(url)
    except ValueError as error:
        raise URLValidationError(f"URL non valido: {url}: {error}") from error
    if parsed_url.scheme not in allowed_schemes or not parsed_url.netloc:
        raise URLValidationError(f"URL non valido: {url}")

    try:
        response = session.get(
            url,
            headers={"User-Agent": user_agent},
            timeout=timeout,
            allow_redirects=True,
        )
    except (requests.RequestException, ValueError) as error:
        raise URLValidationError(f"Richiesta non riuscita per {url}: {error}") from error

    if response.status_code != 200:
        raise URLValidationError(
            f"HTTP {response.status_code} per {url} (URL finale: {response.url})"
        )
    names = [municipality] if require_full_name else municipality_names(municipality)
    if not validate_html_content(
        response.text,
        names,
        require_full_name=require_full_name,
    ):
        raise URLValidationError(
            f"La pagina {response.url} non contiene nome del comune e indicatori istituzionali"
        )
    return response.url


def preferred_search_url(url: str, domain_suffixes: list[str]) -> bool:
    """Indica se un risultato appartiene ai domini istituzionali prioritari."""
    hostname = urlparse(url).hostname
    if hostname is None:
        return False
    hostname = hostname.lower().rstrip(".")
    return any(hostname.endswith(suffix) for suffix in domain_suffixes)

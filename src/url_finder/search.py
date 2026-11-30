"""Ricerca web di fallback per i siti istituzionali comunali."""

from urllib.parse import urlparse

from .validation import preferred_search_url


def search_web_urls(
    municipality: str,
    max_results: int,
    preferred_domain_suffixes: list[str],
    allowed_schemes: list[str],
) -> list[str]:
    """Cerca risultati web e ordina prima i domini istituzionali italiani."""
    try:
        from ddgs import DDGS
        from ddgs.exceptions import DDGSException
    except ImportError as error:
        raise RuntimeError("La ricerca web richiede la dipendenza 'ddgs'.") from error

    query = f'"Comune di {municipality}" sito ufficiale'
    try:
        results = DDGS().text(query, max_results=max_results)
    except DDGSException as error:
        raise RuntimeError(f"Ricerca web non riuscita: {error}") from error

    urls: list[str] = []
    for result in results:
        url = result.get("href") or result.get("url")
        if not isinstance(url, str):
            continue
        try:
            parsed_url = urlparse(url)
        except ValueError:
            continue
        if (
            parsed_url.scheme in allowed_schemes
            and parsed_url.netloc
        ):
            urls.append(url)
    return sorted(
        dict.fromkeys(urls),
        key=lambda url: not preferred_search_url(url, preferred_domain_suffixes),
    )

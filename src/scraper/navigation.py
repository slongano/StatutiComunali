"""Navigazione dei portali e individuazione delle schede documentali."""

import logging
import re
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup

from src.scraper.http_client import HttpClient
from src.scraper.models import Community, DocumentCandidate, DocumentKind
from src.scraper.text_utils import fold_text

LOGGER = logging.getLogger(__name__)
PageContext = DocumentKind | Literal["regolamenti"]


class NavigationError(RuntimeError):
    """Errore HTTP non recuperabile durante la navigazione del portale."""


@dataclass(frozen=True)
class _InternalSearchForm:
    """Parametri essenziali di un form di ricerca GET del portale."""

    action_url: str
    query_field: str
    hidden_fields: tuple[tuple[str, str], ...]


def extract_document_candidates(
    html: str,
    page_url: str,
    scraper_settings: Mapping[str, Any],
    *,
    context_type: PageContext | None = None,
    context_title: str | None = None,
    allowed_schemes: list[str] | None = None,
) -> list[DocumentCandidate]:
    """Estrae i link diretti ai PDF di statuto e regolamenti target."""
    soup = BeautifulSoup(html, "html.parser")
    page_title = _page_title(soup)
    candidates: list[DocumentCandidate] = []
    seen_urls: set[tuple[str, str]] = set()
    extensions = tuple(
        str(extension).casefold()
        for extension in scraper_settings["document_extensions"]
    )
    schemes = allowed_schemes or ["http", "https"]

    for anchor in soup.select("a[href]"):
        href = str(anchor.get("href", "")).strip()
        file_url = urljoin(page_url, href)
        parsed_url = urlsplit(file_url)
        if parsed_url.scheme not in schemes or not parsed_url.netloc:
            continue

        label = " ".join(
            part
            for part in (
                anchor.get_text(" ", strip=True),
                str(anchor.get("title", "")),
                str(anchor.get("aria-label", "")),
            )
            if part
        ).strip()
        search_text = f"{label} {href} {_nearby_description(anchor)}"
        if context_type == "statuto" and _is_excluded_statute(
            search_text, scraper_settings
        ):
            continue
        kind = _classify_document(search_text, scraper_settings)
        is_document_file = parsed_url.path.casefold().endswith(extensions)
        if kind is None and is_document_file and context_type == "statuto":
            kind = "statuto"
        elif kind is None and is_document_file and context_type == "regolamento":
            kind = "regolamento"
        if not is_document_file or kind is None:
            continue

        key = (kind, file_url)
        if key in seen_urls:
            continue
        seen_urls.add(key)
        title = label
        if _classify_document(title, scraper_settings) != kind:
            if context_title:
                title = context_title
            elif (
                _classify_document(_nearby_description(anchor), scraper_settings)
                == kind
            ):
                title = _nearby_description(anchor)
            elif _classify_document(page_title, scraper_settings) == kind:
                title = page_title
            else:
                title = _title_from_url(file_url) or page_title or title
        candidates.append(
            DocumentCandidate(
                tipo_documento=kind,
                titolo_ufficiale=title,
                pagina_scheda_url=page_url,
                file_url=file_url,
            )
        )
    return candidates


class SiteNavigator:
    """Cerca i documenti nei percorsi noti e nei link istituzionali interni."""

    def __init__(
        self,
        settings: Mapping[str, Any],
        http_client: HttpClient,
    ) -> None:
        """Inizializza la navigazione con le regole del file YAML."""
        self._settings = settings
        self._scraper = settings.get("scraper", {})
        self._http = settings.get("http", {})
        self._client = http_client
        self._page_html: dict[str, str] = {}

    def find_documents(self, community: Community) -> list[DocumentCandidate]:
        """Restituisce tutti i documenti target individuati per il comune."""
        home_url = community.url_sito_ufficiale
        home_host = urlsplit(home_url).hostname
        max_document_link_depth = int(self._scraper.get("max_document_link_depth", 2))
        queue: deque[tuple[str, int, PageContext | None, str | None, str]] = deque(
            [(home_url, 0, None, None, home_url)]
        )
        queued_urls = {home_url}
        search_forms: dict[tuple[str, str], _InternalSearchForm] = {}
        for route in self._scraper.get("known_paths", []):
            if not isinstance(route, Mapping):
                continue
            route_host = str(route.get("host", "")).casefold()
            if route_host and route_host != (home_host or "").casefold():
                continue
            path = str(route.get("path", "")).strip()
            if not path:
                continue
            context = route.get("context")
            context_type: PageContext | None = None
            if context == "statuto":
                context_type = "statuto"
            elif context == "regolamento":
                context_type = "regolamento"
            elif context == "regolamenti":
                context_type = "regolamenti"
            route_url = urljoin(home_url, path)
            if route_url not in queued_urls:
                queue.append((route_url, 0, context_type, None, home_url))
                queued_urls.add(route_url)

        visited: set[str] = set()
        documents: dict[tuple[str, str], DocumentCandidate] = {}
        italian_version_queued = False

        while queue:
            url, depth, context_type, context_title, source_page = queue.popleft()
            queued_urls.discard(url)
            if url in visited:
                continue
            visited.add(url)
            LOGGER.info("Esamino la pagina del comune %s: %s", community.comune, url)
            response = self._client.get(url)
            status_code = int(response.status_code)
            if status_code in {404, 410}:
                continue
            if status_code >= 400:
                raise NavigationError(
                    f"HTTP {status_code} durante la navigazione di {url}"
                )

            final_url = str(response.url or url)
            visited.add(final_url)
            content = bytes(response.content)
            content_type = str(response.headers.get("Content-Type", "")).casefold()
            if _is_pdf_response(final_url, content_type, content, self._scraper):
                if context_type is not None:
                    candidate = DocumentCandidate(
                        tipo_documento=context_type,
                        titolo_ufficiale=context_title or _title_from_url(final_url),
                        pagina_scheda_url=source_page,
                        file_url=final_url,
                    )
                    documents[(candidate.tipo_documento, candidate.file_url)] = (
                        candidate
                    )
                continue

            html = str(response.text)
            self._page_html[final_url] = html
            soup = BeautifulSoup(html, "html.parser")
            for form in _extract_internal_search_forms(soup, final_url, home_host):
                search_forms.setdefault((form.action_url, form.query_field), form)
            candidates = extract_document_candidates(
                html,
                final_url,
                self._scraper,
                context_type=context_type,
                context_title=context_title,
                allowed_schemes=list(
                    self._http.get("allowed_url_schemes", ["http", "https"])
                ),
            )
            for candidate in candidates:
                documents[(candidate.tipo_documento, candidate.file_url)] = candidate

            if not italian_version_queued:
                italian_url = _italian_version_url(
                    soup,
                    final_url,
                    home_host,
                    self._scraper,
                )
                if italian_url and italian_url not in visited:
                    italian_version_queued = True
                    queue.appendleft((italian_url, depth, None, None, final_url))
                    queued_urls.add(italian_url)

            if depth >= max_document_link_depth:
                continue
            for anchor in soup.select("a[href]"):
                href = str(anchor.get("href", "")).strip()
                target_url = urljoin(final_url, href)
                if not _same_host(target_url, home_host):
                    continue
                if (
                    target_url in visited
                    or target_url in queued_urls
                    or target_url == final_url
                ):
                    continue
                label = " ".join(
                    part
                    for part in (
                        anchor.get_text(" ", strip=True),
                        str(anchor.get("title", "")),
                        str(anchor.get("aria-label", "")),
                    )
                    if part
                ).strip()
                search_text = f"{label} {href} {_nearby_description(anchor)}"
                kind = _classify_page_link(search_text, self._scraper)
                is_file = (
                    urlsplit(target_url)
                    .path.casefold()
                    .endswith(
                        tuple(
                            str(extension).casefold()
                            for extension in self._scraper["document_extensions"]
                        )
                    )
                )
                if is_file:
                    continue
                if kind is None:
                    continue
                nearby_title = _nearby_description(anchor)
                context_title = None
                if _classify_document(label, self._scraper) == kind:
                    context_title = label
                elif _classify_document(nearby_title, self._scraper) == kind:
                    context_title = nearby_title
                else:
                    context_title = _title_from_url(target_url)
                entry = (
                    target_url,
                    depth + 1,
                    kind,
                    context_title,
                    final_url,
                )
                queue.append(entry)
                queued_urls.add(target_url)

        found_kinds = {document.tipo_documento for document in documents.values()}
        if search_forms and not {"statuto", "regolamento"}.issubset(found_kinds):
            self._search_missing_documents(
                community,
                home_host,
                visited,
                search_forms.values(),
                documents,
            )

        candidates = list(documents.values())
        statutes = [
            candidate
            for candidate in candidates
            if candidate.tipo_documento == "statuto"
        ]
        if len(statutes) > 1:
            selected_statute = max(
                statutes,
                key=lambda candidate: _statute_candidate_score(
                    candidate,
                    community,
                ),
            )
            candidates = [
                candidate
                for candidate in candidates
                if candidate.tipo_documento != "statuto"
            ]
            candidates.insert(0, selected_statute)
        return candidates

    def _search_missing_documents(
        self,
        community: Community,
        home_host: str | None,
        visited: set[str],
        search_forms: Iterable[_InternalSearchForm],
        documents: dict[tuple[str, str], DocumentCandidate],
    ) -> None:
        """Cerca i documenti mancanti nei form interni rilevati sul portale."""
        query_settings = self._scraper.get("internal_search_queries", {})
        max_results = int(self._scraper.get("internal_search_max_results", 5))
        allowed_schemes = list(self._http.get("allowed_url_schemes", ["http", "https"]))

        for kind in ("statuto", "regolamento"):
            if any(document.tipo_documento == kind for document in documents.values()):
                continue
            raw_queries = (
                query_settings.get(kind, [])
                if isinstance(query_settings, Mapping)
                else []
            )
            queries = [
                str(template)
                .replace("{comune}", community.comune)
                .replace("{slug}", community.slug)
                for template in raw_queries
                if str(template).strip()
            ]
            for query in queries:
                for form in search_forms:
                    search_url = _build_search_url(form, query)
                    if search_url in visited:
                        continue
                    visited.add(search_url)
                    LOGGER.info(
                        "Cerco '%s' tramite la ricerca interna del comune %s",
                        query,
                        community.comune,
                    )
                    response = self._client.get(search_url)
                    status_code = int(response.status_code)
                    if status_code in {404, 410}:
                        continue
                    if status_code >= 400:
                        raise NavigationError(
                            f"HTTP {status_code} durante la ricerca interna in "
                            f"{search_url}"
                        )

                    results_url = str(response.url or search_url)
                    if not _same_host(results_url, home_host):
                        continue
                    html = str(response.text)
                    self._page_html[results_url] = html
                    for candidate in extract_document_candidates(
                        html,
                        results_url,
                        self._scraper,
                        allowed_schemes=allowed_schemes,
                    ):
                        documents[(candidate.tipo_documento, candidate.file_url)] = (
                            candidate
                        )

                    if any(
                        document.tipo_documento == kind
                        for document in documents.values()
                    ):
                        break

                    soup = BeautifulSoup(html, "html.parser")
                    result_count = 0
                    for anchor in soup.select("a[href]"):
                        href = str(anchor.get("href", "")).strip()
                        page_url = urljoin(results_url, href)
                        if (
                            not _same_host(page_url, home_host)
                            or page_url in visited
                            or page_url == results_url
                        ):
                            continue
                        parsed_url = urlsplit(page_url)
                        if parsed_url.scheme not in allowed_schemes:
                            continue
                        if parsed_url.path.casefold().endswith(
                            tuple(
                                str(extension).casefold()
                                for extension in self._scraper["document_extensions"]
                            )
                        ):
                            continue
                        label = " ".join(
                            part
                            for part in (
                                anchor.get_text(" ", strip=True),
                                str(anchor.get("title", "")),
                                str(anchor.get("aria-label", "")),
                            )
                            if part
                        ).strip()
                        nearby_text = _nearby_description(anchor)
                        search_text = f"{label} {href} {nearby_text}"
                        if _classify_page_link(search_text, self._scraper) != kind:
                            continue

                        visited.add(page_url)
                        page_response = self._client.get(page_url)
                        page_status = int(page_response.status_code)
                        if page_status in {404, 410}:
                            continue
                        if page_status >= 400:
                            raise NavigationError(
                                f"HTTP {page_status} durante la lettura del risultato "
                                f"di ricerca {page_url}"
                            )
                        final_page_url = str(page_response.url or page_url)
                        if not _same_host(final_page_url, home_host):
                            continue
                        page_html = str(page_response.text)
                        self._page_html[final_page_url] = page_html
                        context_title = (
                            label
                            if _classify_document(label, self._scraper) == kind
                            else nearby_text
                        )
                        for candidate in extract_document_candidates(
                            page_html,
                            final_page_url,
                            self._scraper,
                            context_type=kind,
                            context_title=context_title,
                            allowed_schemes=allowed_schemes,
                        ):
                            documents[
                                (candidate.tipo_documento, candidate.file_url)
                            ] = candidate
                        result_count += 1
                        if result_count >= max_results:
                            break
                    if any(
                        document.tipo_documento == kind
                        for document in documents.values()
                    ):
                        break
                if any(
                    document.tipo_documento == kind for document in documents.values()
                ):
                    break

    def get_page_html(self, url: str) -> str:
        """Restituisce l'HTML già visitato o lo recupera per i metadati."""
        if url in self._page_html:
            return self._page_html[url]
        response = self._client.get(url)
        if int(response.status_code) >= 400:
            raise NavigationError(
                f"HTTP {response.status_code} leggendo la scheda {url}"
            )
        html = str(response.text)
        self._page_html[url] = html
        return html


def _classify_document(
    text: str,
    scraper_settings: Mapping[str, Any],
) -> DocumentKind | None:
    """Classifica un titolo come statuto o regolamento di interesse."""
    if _contains_any_keyword(text, scraper_settings.get("statute_keywords", [])):
        if _is_excluded_statute(text, scraper_settings):
            return None
        return "statuto"

    if _contains_any_keyword(
        text,
        scraper_settings.get("regulation_excluded_keywords", []),
    ):
        return None
    if _contains_any_keyword(text, scraper_settings.get("referendum_keywords", [])):
        return "regolamento"
    return None


def _classify_page_link(
    text: str,
    scraper_settings: Mapping[str, Any],
) -> DocumentKind | None:
    """Evita di scambiare pagine tematiche per schede di regolamenti."""
    kind = _classify_document(text, scraper_settings)
    if kind == "regolamento" and not _is_regulation_document(text, scraper_settings):
        return None
    return kind


def _is_regulation_document(
    text: str,
    scraper_settings: Mapping[str, Any],
) -> bool:
    """Verifica se il testo identifica esplicitamente un atto regolamentare."""
    return _contains_any_keyword(
        text,
        scraper_settings["regulation_document_keywords"],
    )


def _is_excluded_statute(
    text: str,
    scraper_settings: Mapping[str, Any],
) -> bool:
    """Esclude bozze e procedimenti nei titoli di statuti."""
    return _contains_any_keyword(
        text,
        scraper_settings.get("statute_excluded_keywords", []),
    )


def _contains_any_keyword(text: str, keywords: Iterable[Any]) -> bool:
    """Confronta parole e frasi intere evitando corrispondenze parziali."""
    normalized_text = _normalize_search_text(text)
    padded_text = f" {normalized_text} "
    return any(
        normalized_keyword
        and f" {normalized_keyword} " in padded_text
        for normalized_keyword in (
            _normalize_search_text(str(keyword)) for keyword in keywords
        )
    )


def _normalize_search_text(text: str) -> str:
    """Normalizza accenti e separatori per confrontare termini completi."""
    return " ".join(re.sub(r"[\W_]+", " ", fold_text(text)).split())


def _statute_candidate_score(
    candidate: DocumentCandidate,
    community: Community,
) -> int:
    """Privilegia lo statuto comunale esplicito rispetto ad altri statuti."""
    title = _normalize_search_text(candidate.titolo_ufficiale)
    score = 0
    if "statuto comunale" in title:
        score += 100
    if "vigente" in title:
        score += 20
    community_name = _normalize_search_text(community.comune)
    if community_name and f" {community_name} " in f" {title} ":
        score += 10
    return score


def _nearby_description(anchor: Any) -> str:
    """Recupera il testo breve del contenitore immediato del collegamento."""
    parent = anchor.parent
    if parent is None or parent.name in {"[document]", "body", "html"}:
        return ""
    text = parent.get_text(" ", strip=True)
    return text if len(text) <= 500 else ""


def _italian_version_url(
    soup: BeautifulSoup,
    current_url: str,
    home_host: str | None,
    scraper_settings: Mapping[str, Any],
) -> str | None:
    """Individua il collegamento alla versione italiana del portale."""
    language_codes = scraper_settings["language_codes"]
    italian_codes = [str(code).casefold() for code in language_codes["italian"]]
    for element in soup.select("a[href], link[href]"):
        href = str(element.get("href", "")).strip()
        candidate = urljoin(current_url, href)
        if not _same_host(candidate, home_host) or candidate == current_url:
            continue
        language = str(element.get("hreflang", element.get("lang", ""))).casefold()
        label = fold_text(
            " ".join(
                (
                    element.get_text(" ", strip=True),
                    str(element.get("title", "")),
                    href,
                )
            )
        )
        path_segments = [
            segment.casefold()
            for segment in urlsplit(candidate).path.strip("/").split("/")
            if segment
        ]
        if (
            language.startswith("it")
            or any(term in label for term in ("italiano", "italienisch"))
            or bool(set(italian_codes).intersection(path_segments))
        ):
            return candidate

    current_parts = urlsplit(current_url)
    segments = [
        segment for segment in current_parts.path.strip("/").split("/") if segment
    ]
    german_codes = {str(code).casefold() for code in language_codes["german"]}
    if segments and segments[0].casefold() in german_codes and italian_codes:
        segments[0] = italian_codes[0]
        italian_path = "/" + "/".join(segments)
        if current_parts.path.endswith("/"):
            italian_path += "/"
        return urlunsplit(
            (
                current_parts.scheme,
                current_parts.netloc,
                italian_path,
                current_parts.query,
                current_parts.fragment,
            )
        )
    return None


def _is_pdf_response(
    url: str,
    content_type: str,
    content: bytes,
    scraper_settings: Mapping[str, Any],
) -> bool:
    """Riconosce file PDF anche quando l'URL non ha un'estensione esplicita."""
    extensions = tuple(
        str(extension).casefold()
        for extension in scraper_settings["document_extensions"]
    )
    return (
        urlsplit(url).path.casefold().endswith(extensions)
        or "application/pdf" in content_type
        or content.lstrip().startswith(b"%PDF-")
    )


def _page_title(soup: BeautifulSoup) -> str:
    """Restituisce il titolo visibile più pertinente alla scheda."""
    heading = soup.find(["h1", "h2"])
    if heading is not None:
        title = heading.get_text(" ", strip=True)
        if title:
            return title
    title_element = soup.find("title")
    return title_element.get_text(" ", strip=True) if title_element else ""


def _same_host(url: str, host: str | None) -> bool:
    """Limita l'esplorazione HTML al dominio del sito ufficiale."""
    return bool(host and urlsplit(url).hostname == host)


def _title_from_url(url: str) -> str:
    """Ricava un titolo di ripiego dal nome del file."""
    name = urlsplit(url).path.rsplit("/", maxsplit=1)[-1]
    return name.rsplit(".", maxsplit=1)[0].replace("_", " ").replace("-", " ")


def _extract_internal_search_forms(
    soup: BeautifulSoup,
    page_url: str,
    home_host: str | None,
) -> list[_InternalSearchForm]:
    """Individua form GET interni che espongono un campo di ricerca."""
    forms: list[_InternalSearchForm] = []
    search_terms = ("search", "cerca", "ricerca", "query", "keyword", "term")
    for form in soup.select("form"):
        action_url = urljoin(page_url, str(form.get("action", "")).strip() or page_url)
        if not _same_host(action_url, home_host):
            continue
        if str(form.get("method", "get")).casefold() != "get":
            continue

        search_input = None
        for input_element in form.select("input[name]"):
            field_name = str(input_element.get("name", "")).strip()
            descriptor = fold_text(
                " ".join(
                    (
                        field_name,
                        str(input_element.get("placeholder", "")),
                        str(input_element.get("aria-label", "")),
                    )
                )
            )
            if str(input_element.get("type", "")).casefold() == "search" or any(
                term in descriptor for term in search_terms
            ):
                search_input = input_element
                break
        if search_input is None:
            continue

        hidden_fields = tuple(
            (
                str(input_element.get("name", "")).strip(),
                str(input_element.get("value", "")),
            )
            for input_element in form.select('input[type="hidden"][name]')
        )
        forms.append(
            _InternalSearchForm(
                action_url=action_url,
                query_field=str(search_input.get("name", "")).strip(),
                hidden_fields=hidden_fields,
            )
        )
    return forms


def _build_search_url(form: _InternalSearchForm, query: str) -> str:
    """Costruisce l'URL GET mantenendo i parametri del form e dell'azione."""
    parsed_url = urlsplit(form.action_url)
    parameters = [
        (name, value)
        for name, value in parse_qsl(parsed_url.query, keep_blank_values=True)
        if name != form.query_field
    ]
    parameters.extend(
        (name, value) for name, value in form.hidden_fields if name != form.query_field
    )
    parameters.append((form.query_field, query))
    return urlunsplit(
        (
            parsed_url.scheme,
            parsed_url.netloc,
            parsed_url.path,
            urlencode(parameters),
            parsed_url.fragment,
        )
    )

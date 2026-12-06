"""Navigazione dei portali e individuazione delle schede documentali."""

import base64
import binascii
import json
import logging
import re
from collections import deque
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

from src.scraper.http_client import HttpClient
from src.scraper.models import Community, DocumentCandidate, DocumentKind
from src.scraper.text_utils import fold_text

LOGGER = logging.getLogger(__name__)
PageContext = DocumentKind | Literal["regolamenti"]
_SCRIPT_URL_PATTERN = re.compile(
    r"""['"](
        (?:https?://|//|/|\.\.?/)[^'"]+
        |(?:[A-Za-z0-9._~-]+/)+[A-Za-z0-9._~-]+(?:\?[^'"]*)?
        |[A-Za-z0-9._~-]+\?[^'"]+
    )['"]""",
    re.IGNORECASE | re.VERBOSE,
)
_SCRIPT_BASE64_URL_PATTERN = re.compile(
    r"""atob\(\s*['"]([A-Za-z0-9+/=_-]+)['"]\s*\)""",
    re.IGNORECASE,
)


class NavigationError(RuntimeError):
    """Errore HTTP non recuperabile durante la navigazione del portale."""


def _is_transparency_acts_route_url(url: str) -> bool:
    """Riconosce gli endpoint configurati della sezione Atti generali."""
    parsed_url = urlsplit(url)
    segments = tuple(
        fold_text(unquote(segment)).replace("_", "-").replace(" ", "-")
        for segment in parsed_url.path.split("/")
        if segment
    )
    expected_segments = (
        "amministrazione-trasparente",
        "disposizioni-generali",
        "atti-generali",
    )
    if any(
        segments[index : index + len(expected_segments)] == expected_segments
        for index in range(len(segments) - len(expected_segments) + 1)
    ):
        return True

    query = dict(parse_qsl(parsed_url.query))
    return (
        parsed_url.path.casefold().endswith("trasparenzaamministrativadocs.aspx")
        and query.get("CP") == "3"
    )


@dataclass(frozen=True)
class _InternalSearchForm:
    """Parametri essenziali di un form di ricerca interno."""

    action_url: str
    query_field: str
    hidden_fields: tuple[tuple[str, str], ...]
    method: Literal["get", "post"]
    postback_target: str | None = None
    postback_argument: str | None = None
    multipart: bool = False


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
    context_fallbacks: set[tuple[str, str]] = set()
    explicit_kinds: set[DocumentKind] = set()
    extensions = tuple(
        str(extension).casefold()
        for extension in scraper_settings["document_extensions"]
    )
    schemes = allowed_schemes or ["http", "https"]

    for anchor in soup.select(
        "a[href], iframe[src], [onclick], [data-url], [data-href]"
    ):
        target_urls = _element_link_targets(anchor, page_url, schemes)
        if not target_urls:
            continue
        label = _element_link_label(anchor)
        search_text = (
            f"{label} {' '.join(target_urls)} {_nearby_description(anchor)}"
        )
        if context_type == "statuto" and _is_excluded_statute(
            search_text, scraper_settings
        ):
            continue
        kind = _classify_document(search_text, scraper_settings)
        for file_url in target_urls:
            parsed_url = urlsplit(file_url)
            is_document_file = parsed_url.path.casefold().endswith(extensions)
            candidate_kind = kind
            if (
                candidate_kind is None
                and is_document_file
                and context_type in {"statuto", "regolamento"}
            ):
                candidate_kind = context_type
                is_context_fallback = True
            else:
                is_context_fallback = False
            if not is_document_file or candidate_kind is None:
                continue

            key = (candidate_kind, file_url)
            if key in seen_urls:
                continue
            seen_urls.add(key)
            if is_context_fallback:
                context_fallbacks.add(key)
            else:
                explicit_kinds.add(candidate_kind)
            title = label
            if _classify_document(title, scraper_settings) != candidate_kind:
                if context_title:
                    title = context_title
                elif (
                    _classify_document(_nearby_description(anchor), scraper_settings)
                    == candidate_kind
                ):
                    title = _nearby_description(anchor)
                elif _classify_document(page_title, scraper_settings) == candidate_kind:
                    title = page_title
                else:
                    title = _title_from_url(file_url) or page_title or title
            candidates.append(
                DocumentCandidate(
                    tipo_documento=candidate_kind,
                    titolo_ufficiale=title,
                    pagina_scheda_url=page_url,
                    file_url=file_url,
                )
            )
    return [
        candidate
        for candidate in candidates
        if (candidate.tipo_documento, candidate.file_url) not in context_fallbacks
        or candidate.tipo_documento not in explicit_kinds
    ]


def _element_link_label(element: Any) -> str:
    """Unisce il testo visibile e le etichette accessibili di un collegamento."""
    return " ".join(
        part
        for part in (
            element.get_text(" ", strip=True),
            str(element.get("title", "")),
            str(element.get("aria-label", "")),
        )
        if part
    ).strip()


def _element_link_targets(
    element: Any,
    page_url: str,
    allowed_schemes: list[str],
) -> list[str]:
    """Estrae URL diretti e URL letterali da attributi JavaScript del link."""
    raw_targets: list[str] = []
    href = str(element.get("href", element.get("src", ""))).strip()
    if href and not href.startswith("#"):
        if not href.casefold().startswith("javascript:"):
            raw_targets.append(href)
        script_values = [href]
    else:
        script_values = []

    for attribute in ("onclick", "data-url", "data-href"):
        value = str(element.get(attribute, "")).strip()
        if not value:
            continue
        script_values.append(value)
        if attribute != "onclick" and (
            value.startswith(("http://", "https://", "//", "/", "./", "../"))
        ):
            raw_targets.append(value)

    for value in script_values:
        normalized_value = value.replace(r"\/", "/")
        value_without_encoded_urls = _SCRIPT_BASE64_URL_PATTERN.sub(
            "", normalized_value
        )
        raw_targets.extend(
            _SCRIPT_URL_PATTERN.findall(value_without_encoded_urls)
        )
        for encoded_url in _SCRIPT_BASE64_URL_PATTERN.findall(value):
            try:
                decoded_url = base64.b64decode(
                    encoded_url + "=" * (-len(encoded_url) % 4),
                    altchars=b"-_",
                    validate=True,
                ).decode("utf-8")
            except (binascii.Error, UnicodeDecodeError):
                continue
            if decoded_url.startswith(
                ("http://", "https://", "//", "/", "./", "../")
            ):
                raw_targets.append(decoded_url)

    targets: list[str] = []
    for raw_target in raw_targets:
        target_url = urljoin(page_url, raw_target)
        parsed_url = urlsplit(target_url)
        if (
            parsed_url.scheme in allowed_schemes
            and parsed_url.netloc
            and target_url not in targets
        ):
            targets.append(target_url)
    return targets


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
        self.technical_errors: list[str] = []
        self.unverified_document_kinds: set[DocumentKind] = set()
        self.transparency_section_configured = False
        self.transparency_section_checked = False
        self._transparency_document_keys: set[tuple[DocumentKind, str]] = set()

    def find_documents(self, community: Community) -> list[DocumentCandidate]:
        """Restituisce tutti i documenti target individuati per il comune."""
        self._page_html.clear()
        self.technical_errors.clear()
        self.unverified_document_kinds.clear()
        self.transparency_section_configured = False
        self.transparency_section_checked = False
        self._transparency_document_keys.clear()
        home_url = community.url_sito_ufficiale
        home_host = urlsplit(home_url).hostname
        max_document_link_depth = int(self._scraper.get("max_document_link_depth", 2))
        queue: deque[tuple[str, int, PageContext | None, str | None, str]] = deque(
            [(home_url, 0, None, None, home_url)]
        )
        queued_urls = {home_url}
        deferred_routes: list[tuple[str, int, PageContext | None, str | None, str]] = []
        fallback_route_urls: set[str] = set()
        transparency_route_urls: set[str] = set()
        transparency_page_urls: set[str] = set()
        search_forms: dict[tuple[str, str, str], _InternalSearchForm] = {}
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
            if _is_transparency_acts_route_url(route_url):
                transparency_route_urls.add(route_url)
                transparency_page_urls.add(route_url)
                self.transparency_section_configured = True
            if route_url not in queued_urls:
                route_entry = (route_url, 0, context_type, None, home_url)
                deferred_routes.append(route_entry)
                fallback_route_urls.add(route_url)
                queued_urls.add(route_url)

        entrypoint_settings = self._scraper.get("additional_entrypoints", {})
        if not isinstance(entrypoint_settings, Mapping):
            raise NavigationError(
                "La configurazione additional_entrypoints deve essere una mappa."
            )
        raw_entrypoints = entrypoint_settings.get(community.slug, [])
        if not isinstance(raw_entrypoints, list):
            raise NavigationError(
                f"Gli entrypoint aggiuntivi di {community.comune} devono essere "
                "una lista."
            )
        for entrypoint in raw_entrypoints:
            if not isinstance(entrypoint, Mapping):
                raise NavigationError(
                    f"Entry point aggiuntivo non valido per {community.comune}."
                )
            entrypoint_url = str(entrypoint.get("url", "")).strip()
            entrypoint_context = entrypoint.get("context")
            if entrypoint_context not in {"statuto", "regolamento", "regolamenti"}:
                raise NavigationError(
                    f"Contesto non valido nell'entry point di {community.comune}."
                )
            if not _is_allowed_document_host(
                entrypoint_url, home_host, self._scraper
            ):
                raise NavigationError(
                    f"Host non autorizzato nell'entry point di {community.comune}: "
                    f"{entrypoint_url}"
                )
            if entrypoint_url not in queued_urls:
                queue.append(
                    (entrypoint_url, 0, entrypoint_context, None, home_url)
                )
                queued_urls.add(entrypoint_url)
            if _is_transparency_acts_route_url(entrypoint_url):
                transparency_route_urls.add(entrypoint_url)
                transparency_page_urls.add(entrypoint_url)
                self.transparency_section_configured = True

        def queue_deferred_routes() -> None:
            found_kinds = {
                document.tipo_documento for document in documents.values()
            }
            all_documents_found = {"statuto", "regolamento"}.issubset(found_kinds)
            queue.extend(
                route
                for route in deferred_routes
                if not all_documents_found or route[0] in transparency_route_urls
            )
            deferred_routes.clear()

        def mark_existing_section_candidates(page_url: str) -> None:
            for candidate in documents.values():
                if candidate.pagina_scheda_url == page_url:
                    self._transparency_document_keys.add(
                        (candidate.tipo_documento, candidate.file_url)
                    )

        visited: set[str] = set()
        documents: dict[tuple[str, str], DocumentCandidate] = {}
        italian_version_queued = False

        while queue or deferred_routes:
            if not queue:
                queue_deferred_routes()
                if not queue:
                    break
            url, depth, context_type, context_title, source_page = queue.popleft()
            queued_urls.discard(url)
            if url in fallback_route_urls and url not in transparency_route_urls and {
                "statuto",
                "regolamento",
            }.issubset({document.tipo_documento for document in documents.values()}):
                continue
            if url in visited:
                continue
            visited.add(url)
            LOGGER.info("Esamino la pagina del comune %s: %s", community.comune, url)
            try:
                response = self._client.get(url)
            except requests.Timeout:
                LOGGER.warning("Timeout durante la navigazione di %s; salto la pagina", url)
                if url in transparency_route_urls:
                    self.technical_errors.append(
                        f"Timeout durante la verifica della sezione Atti generali: {url}"
                    )
                continue
            status_code = int(response.status_code)
            if status_code in {404, 410}:
                if url in transparency_route_urls:
                    self.transparency_section_checked = True
                continue
            if status_code == 429:
                LOGGER.warning(
                    "HTTP 429 durante la navigazione di %s; salto la pagina",
                    url,
                )
                if url in transparency_route_urls:
                    self.technical_errors.append(
                        f"HTTP 429 durante la verifica della sezione Atti generali: {url}"
                    )
                continue
            if status_code >= 500:
                if url in transparency_route_urls:
                    self._record_server_error(
                        status_code,
                        "durante la verifica della sezione Atti generali",
                        url,
                        None,
                    )
                    continue
                self._record_server_error(
                    status_code,
                    "durante la navigazione",
                    url,
                    None if url in fallback_route_urls else context_type,
                )
                continue
            if status_code >= 400:
                if url in transparency_route_urls:
                    self.technical_errors.append(
                        f"HTTP {status_code} durante la verifica della sezione "
                        f"Atti generali: {url}"
                    )
                    continue
                raise NavigationError(
                    f"HTTP {status_code} durante la navigazione di {url}"
                )

            final_url = str(response.url or url)
            if url in transparency_page_urls:
                transparency_page_urls.add(final_url)
            if url in transparency_route_urls:
                self.transparency_section_checked = True
            if not _is_allowed_document_host(final_url, home_host, self._scraper):
                continue
            visited.add(final_url)
            content = bytes(response.content)
            content_type = str(response.headers.get("Content-Type", "")).casefold()
            if _is_pdf_response(final_url, content_type, content, self._scraper):
                document_type: DocumentKind | None = context_type
                if context_type == "regolamenti":
                    document_type = _classify_document(
                        f"{context_title or ''} {_title_from_url(final_url)}",
                        self._scraper,
                    )
                if document_type is not None:
                    candidate = DocumentCandidate(
                        tipo_documento=document_type,
                        titolo_ufficiale=context_title or _title_from_url(final_url),
                        pagina_scheda_url=(
                            url if source_page == home_url else source_page
                        ),
                        file_url=final_url,
                    )
                    documents[(candidate.tipo_documento, candidate.file_url)] = (
                        candidate
                    )
                    if url in transparency_page_urls:
                        self._transparency_document_keys.add(
                            (candidate.tipo_documento, candidate.file_url)
                        )
                continue

            html = str(response.text)
            self._page_html[final_url] = html
            soup = BeautifulSoup(html, "html.parser")
            page_host = urlsplit(final_url).hostname
            if page_host and _is_allowed_document_host(
                final_url, home_host, self._scraper
            ):
                for form in _extract_internal_search_forms(
                    soup, final_url, page_host
                ):
                    search_forms.setdefault(
                        (form.method, form.action_url, form.query_field), form
                    )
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
                if final_url in transparency_page_urls:
                    self._transparency_document_keys.add(
                        (candidate.tipo_documento, candidate.file_url)
                    )

            if depth == 0 and context_type is None:
                self._search_missing_documents(
                    community,
                    home_host,
                    visited,
                    search_forms.values(),
                    documents,
                    kinds=("statuto", "regolamento"),
                )
                if deferred_routes:
                    queue_deferred_routes()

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

            page_host = urlsplit(final_url).hostname
            if (
                depth < max_document_link_depth
                and context_type is not None
                and page_host
                and home_host
                and page_host.casefold() != home_host.casefold()
            ):
                for grid_url in _maggioli_grid_urls(soup, final_url):
                    if final_url in transparency_page_urls:
                        transparency_page_urls.add(grid_url)
                        mark_existing_section_candidates(grid_url)
                    if (
                        _is_allowed_document_host(
                            grid_url, home_host, self._scraper
                        )
                        and grid_url not in visited
                        and grid_url not in queued_urls
                    ):
                        queue.append(
                            (
                                grid_url,
                                depth + 1,
                                context_type,
                                context_title,
                                final_url,
                            )
                        )
                        queued_urls.add(grid_url)
                        if final_url in transparency_page_urls:
                            transparency_page_urls.add(grid_url)

            if depth >= max_document_link_depth:
                continue
            for anchor in soup.select(
                "a[href], iframe[src], [onclick], [data-url], [data-href]"
            ):
                target_urls = _element_link_targets(
                    anchor,
                    final_url,
                    list(self._http.get("allowed_url_schemes", ["http", "https"])),
                )
                if not target_urls:
                    continue
                label = _element_link_label(anchor)
                nearby_title = _nearby_description(anchor)
                search_text = (
                    f"{label} {' '.join(target_urls)} {nearby_title}"
                )
                kind = _classify_page_link(search_text, self._scraper)
                if (
                    kind is None
                    and anchor.name == "iframe"
                    and context_type is not None
                ):
                    kind = context_type
                if (
                    kind is None
                    and context_type in {"statuto", "regolamento"}
                    and _is_document_download_link(f"{label} {nearby_title}")
                ):
                    kind = context_type
                if kind is None:
                    continue
                for target_url in target_urls:
                    if final_url in transparency_page_urls:
                        transparency_page_urls.add(target_url)
                        mark_existing_section_candidates(target_url)
                    if not _is_allowed_document_host(
                        target_url, home_host, self._scraper
                    ):
                        continue
                    if (
                        target_url in visited
                        or target_url in queued_urls
                        or target_url == final_url
                    ):
                        continue
                    is_file = urlsplit(target_url).path.casefold().endswith(
                        tuple(
                            str(extension).casefold()
                            for extension in self._scraper["document_extensions"]
                        )
                    )
                    if is_file:
                        continue
                    context_title = None
                    if kind != "regolamenti":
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
        if not {"statuto", "regolamento"}.issubset(found_kinds):
            self._search_missing_documents(
                community,
                home_host,
                visited,
                search_forms.values(),
                documents,
            )

        candidates = _prefer_pdf_over_signed_duplicates(list(documents.values()))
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

    def _record_server_error(
        self,
        status_code: int,
        operation: str,
        url: str,
        context: PageContext | None,
    ) -> None:
        """Registra errori temporanei e i documenti non verificabili."""
        message = f"HTTP {status_code} {operation} {url}"
        if message not in self.technical_errors:
            self.technical_errors.append(message)
        if context == "statuto":
            self.unverified_document_kinds.add("statuto")
        elif context in {"regolamento", "regolamenti"}:
            self.unverified_document_kinds.add("regolamento")
        else:
            self.unverified_document_kinds.update({"statuto", "regolamento"})

    def _search_missing_documents(
        self,
        community: Community,
        home_host: str | None,
        visited: set[str],
        search_forms: Iterable[_InternalSearchForm],
        documents: dict[tuple[str, str], DocumentCandidate],
        *,
        kinds: tuple[DocumentKind, ...] = ("statuto", "regolamento"),
    ) -> None:
        """Cerca i documenti mancanti nei form interni rilevati sul portale."""
        query_settings = self._scraper.get("internal_search_queries", {})
        max_results = int(self._scraper.get("internal_search_max_results", 5))
        allowed_schemes = list(self._http.get("allowed_url_schemes", ["http", "https"]))

        for kind in kinds:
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
                    search_url = (
                        _build_search_url(form, query)
                        if form.method == "get"
                        else form.action_url
                    )
                    request_key = (
                        search_url
                        if form.method == "get"
                        else f"POST {search_url} {query}"
                    )
                    if request_key in visited:
                        continue
                    visited.add(request_key)
                    LOGGER.info(
                        "Cerco '%s' tramite la ricerca interna del comune %s",
                        query,
                        community.comune,
                    )
                    try:
                        if form.method == "get":
                            response = self._client.get(search_url)
                        else:
                            form_data = dict(form.hidden_fields)
                            form_data[form.query_field] = query
                            if form.postback_target is not None:
                                form_data["__EVENTTARGET"] = form.postback_target
                            if form.postback_argument is not None:
                                form_data["__EVENTARGUMENT"] = form.postback_argument
                            response = self._client.post(
                                search_url,
                                form_data,
                                multipart=form.multipart,
                            )
                    except requests.Timeout:
                        LOGGER.warning(
                            "Timeout durante la ricerca interna '%s' in %s; "
                            "proseguo con le altre ricerche",
                            query,
                            search_url,
                        )
                        continue
                    status_code = int(response.status_code)
                    if status_code in {404, 410}:
                        continue
                    if status_code == 429:
                        LOGGER.warning(
                            "HTTP 429 durante la ricerca interna '%s' in %s; "
                            "proseguo con le altre ricerche",
                            query,
                            search_url,
                        )
                        continue
                    if status_code >= 500:
                        self._record_server_error(
                            status_code, "durante la ricerca interna", search_url, kind
                        )
                        continue
                    if status_code >= 400:
                        raise NavigationError(
                            f"HTTP {status_code} durante la ricerca interna in "
                            f"{search_url}"
                        )

                    results_url = str(response.url or search_url)
                    if not _is_allowed_document_host(
                        results_url, home_host, self._scraper
                    ):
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
                    for anchor in soup.select(
                        "a[href], iframe[src], [onclick], [data-url], [data-href]"
                    ):
                        page_urls = _element_link_targets(
                            anchor, results_url, allowed_schemes
                        )
                        if not page_urls:
                            continue
                        label = _element_link_label(anchor)
                        nearby_text = _nearby_description(anchor)
                        search_text = (
                            f"{label} {' '.join(page_urls)} {nearby_text}"
                        )
                        if _classify_page_link(search_text, self._scraper) != kind:
                            continue
                        for page_url in page_urls:
                            if (
                                not _is_allowed_document_host(
                                    page_url, home_host, self._scraper
                                )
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
                                    for extension in self._scraper[
                                        "document_extensions"
                                    ]
                                )
                            ):
                                continue

                            context_title = (
                                label
                                if _classify_document(label, self._scraper) == kind
                                else nearby_text
                            )
                            visited.add(page_url)
                            try:
                                page_response = self._client.get(page_url)
                            except requests.Timeout:
                                LOGGER.warning(
                                    "Timeout leggendo il risultato di ricerca %s; "
                                    "proseguo",
                                    page_url,
                                )
                                continue
                            page_status = int(page_response.status_code)
                            if page_status in {404, 410}:
                                continue
                            if page_status == 429:
                                LOGGER.warning(
                                    "HTTP 429 leggendo il risultato di ricerca %s; "
                                    "proseguo",
                                    page_url,
                                )
                                continue
                            if page_status >= 500:
                                self._record_server_error(
                                    page_status,
                                    "durante la lettura del risultato di ricerca",
                                    page_url,
                                    kind,
                                )
                                continue
                            if page_status >= 400:
                                raise NavigationError(
                                    f"HTTP {page_status} durante la lettura del risultato "
                                    f"di ricerca {page_url}"
                                )
                            final_page_url = str(page_response.url or page_url)
                            if not _is_allowed_document_host(
                                final_page_url, home_host, self._scraper
                            ):
                                continue
                            page_content = bytes(page_response.content)
                            page_content_type = str(
                                page_response.headers.get("Content-Type", "")
                            ).casefold()
                            if _is_pdf_response(
                                final_page_url,
                                page_content_type,
                                page_content,
                                self._scraper,
                            ):
                                candidate = DocumentCandidate(
                                    tipo_documento=kind,
                                    titolo_ufficiale=(
                                        context_title or _title_from_url(final_page_url)
                                    ),
                                    pagina_scheda_url=results_url,
                                    file_url=final_page_url,
                                )
                                documents[(kind, final_page_url)] = candidate
                                result_count += 1
                                if result_count >= max_results:
                                    break
                                continue
                            page_html = str(page_response.text)
                            self._page_html[final_page_url] = page_html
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
                            detail_soup = BeautifulSoup(page_html, "html.parser")
                            for attachment in detail_soup.select(
                                "a[href], iframe[src], [onclick], [data-url], [data-href]"
                            ):
                                attachment_label = _element_link_label(attachment)
                                attachment_description = _nearby_description(
                                    attachment
                                )
                                attachment_text = (
                                    f"{attachment_label} {attachment_description}"
                                )
                                attachment_urls = _element_link_targets(
                                    attachment,
                                    final_page_url,
                                    allowed_schemes,
                                )
                                if not attachment_urls or not (
                                    _is_document_download_link(attachment_text)
                                    or _classify_document(
                                        attachment_text,
                                        self._scraper,
                                    )
                                    == kind
                                ):
                                    continue
                                for attachment_url in attachment_urls:
                                    parsed_attachment_url = urlsplit(attachment_url)
                                    if (
                                        not _is_allowed_document_host(
                                            attachment_url,
                                            home_host,
                                            self._scraper,
                                        )
                                        or parsed_attachment_url.scheme
                                        not in allowed_schemes
                                        or parsed_attachment_url.path.casefold().endswith(
                                            tuple(
                                                str(extension).casefold()
                                                for extension in self._scraper[
                                                    "document_extensions"
                                                ]
                                            )
                                        )
                                        or attachment_url in visited
                                    ):
                                        continue
                                    visited.add(attachment_url)
                                    try:
                                        attachment_response = self._client.get(
                                            attachment_url
                                        )
                                    except requests.Timeout:
                                        LOGGER.warning(
                                            "Timeout leggendo l'allegato di ricerca "
                                            "%s; proseguo",
                                            attachment_url,
                                        )
                                        continue
                                    attachment_status = int(
                                        attachment_response.status_code
                                    )
                                    if attachment_status in {404, 410, 429}:
                                        continue
                                    if attachment_status >= 500:
                                        self._record_server_error(
                                            attachment_status,
                                            "durante la lettura dell'allegato",
                                            attachment_url,
                                            kind,
                                        )
                                        continue
                                    if attachment_status >= 400:
                                        raise NavigationError(
                                            f"HTTP {attachment_status} durante la "
                                            f"lettura dell'allegato {attachment_url}"
                                        )
                                    final_attachment_url = str(
                                        attachment_response.url or attachment_url
                                    )
                                    attachment_content = bytes(
                                        attachment_response.content
                                    )
                                    attachment_content_type = str(
                                        attachment_response.headers.get(
                                            "Content-Type", ""
                                        )
                                    ).casefold()
                                    if not _is_pdf_response(
                                        final_attachment_url,
                                        attachment_content_type,
                                        attachment_content,
                                        self._scraper,
                                    ):
                                        continue
                                    attachment_title = (
                                        attachment_label
                                        if _classify_document(
                                            attachment_label,
                                            self._scraper,
                                        )
                                        == kind
                                        else context_title
                                        or _title_from_url(final_attachment_url)
                                    )
                                    candidate = DocumentCandidate(
                                        tipo_documento=kind,
                                        titolo_ufficiale=attachment_title,
                                        pagina_scheda_url=final_page_url,
                                        file_url=final_attachment_url,
                                    )
                                    documents[(kind, final_attachment_url)] = (
                                        candidate
                                    )
                                    result_count += 1
                                    if result_count >= max_results:
                                        break
                                if result_count >= max_results:
                                    break
                            result_count += 1
                            if result_count >= max_results:
                                break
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
        self._search_maggioli_missing_documents(
            community,
            home_host,
            visited,
            documents,
        )

    def _search_maggioli_missing_documents(
        self,
        community: Community,
        home_host: str | None,
        visited: set[str],
        documents: dict[tuple[str, str], DocumentCandidate],
    ) -> None:
        """Cerca i documenti mancanti nella ricerca globale J-CityGov."""
        search_settings = self._scraper.get("maggioli_search", {})
        if not isinstance(search_settings, Mapping):
            return
        portal_host_suffix = (
            str(search_settings.get("host_suffix", ""))
            .casefold()
            .strip()
            .lstrip(".")
            .rstrip(".")
        )
        endpoint_path = str(search_settings.get("endpoint_path", "")).strip()
        search_service = str(search_settings.get("search_service", "")).strip()
        record_id_suffix = str(
            search_settings.get("record_id_parameter_suffix", "")
        ).strip()
        record_path_template = str(
            search_settings.get("record_path_template", "")
        ).strip()
        result_limit = int(search_settings.get("result_limit", 10))
        if (
            not portal_host_suffix
            or not endpoint_path
            or not search_service
            or not record_id_suffix
            or not record_path_template
            or result_limit < 1
        ):
            return

        trusted_suffixes = tuple(
            str(suffix).casefold().strip().lstrip(".").rstrip(".")
            for suffix in self._scraper.get("trusted_document_host_suffixes", [])
            if str(suffix).strip()
        )
        portal_pages_by_host: dict[str, tuple[str, str]] = {}
        for page_url, page_html in self._page_html.items():
            host = (urlsplit(page_url).hostname or "").casefold()
            if (
                host
                and host != (home_host or "").casefold()
                and (
                    host == portal_host_suffix
                    or host.endswith(f".{portal_host_suffix}")
                )
                and any(
                    host == suffix or host.endswith(f".{suffix}")
                    for suffix in trusted_suffixes
                )
            ):
                portal_pages_by_host.setdefault(host, (page_url, page_html))
        portal_pages = list(portal_pages_by_host.values())
        if not portal_pages:
            return

        query_settings = self._scraper.get("internal_search_queries", {})
        if not isinstance(query_settings, Mapping):
            return
        for portal_page_url, page_html in portal_pages:
            page_parts = urlsplit(portal_page_url)
            portal_origin = urlunsplit(
                (page_parts.scheme, page_parts.netloc, "", "", "")
            )
            auth_match = re.search(
                r"""Liferay\.authToken\s*=\s*['"]([^'"]+)""",
                page_html,
            )
            company_match = re.search(
                r"""getCompanyId\s*:\s*function\s*\(\s*\)\s*\{\s*return\s*['"](\d+)""",
                page_html,
            )
            group_match = re.search(
                r"""getScopeGroupId\s*:\s*function\s*\(\s*\)\s*\{\s*return\s*['"](\d+)""",
                page_html,
            )
            if not auth_match or not company_match or not group_match:
                LOGGER.warning(
                    "Ricerca globale J-CityGov non disponibile: "
                    "parametri di sessione mancanti in %s",
                    portal_page_url,
                )
                continue

            endpoint_url = urljoin(portal_origin, endpoint_path)
            for kind in ("statuto", "regolamento"):
                if any(
                    document.tipo_documento == kind
                    for document in documents.values()
                ):
                    continue
                raw_queries = query_settings.get(kind, [])
                if not isinstance(raw_queries, Iterable) or isinstance(
                    raw_queries, (str, bytes)
                ):
                    continue
                for raw_query in raw_queries:
                    query = (
                        str(raw_query)
                        .replace("{comune}", community.comune)
                        .replace("{slug}", community.slug)
                        .strip()
                    )
                    if len(query) < 3:
                        continue
                    command = {
                        search_service: {
                            "companyId": company_match.group(1),
                            "groupId": group_match.group(1),
                            "keyword": query,
                            "start": 0,
                            "end": result_limit,
                        }
                    }
                    try:
                        response = self._client.post(
                            endpoint_url,
                            {
                                "cmd": json.dumps(command, ensure_ascii=False),
                                "p_auth": auth_match.group(1),
                            },
                        )
                    except requests.Timeout:
                        LOGGER.warning(
                            "Timeout nella ricerca globale J-CityGov '%s' in %s",
                            query,
                            portal_origin,
                        )
                        continue
                    status_code = int(response.status_code)
                    if status_code in {404, 410}:
                        continue
                    if status_code == 429:
                        LOGGER.warning(
                            "HTTP 429 nella ricerca globale J-CityGov '%s' in %s",
                            query,
                            portal_origin,
                        )
                        continue
                    if status_code >= 500:
                        self._record_server_error(
                            status_code,
                            "durante la ricerca globale J-CityGov",
                            endpoint_url,
                            kind,
                        )
                        continue
                    if status_code >= 400:
                        raise NavigationError(
                            f"HTTP {status_code} durante la ricerca globale "
                            f"J-CityGov in {portal_origin}"
                        )
                    try:
                        results = json.loads(str(response.text))
                    except json.JSONDecodeError as error:
                        raise NavigationError(
                            f"Risposta JSON non valida dalla ricerca J-CityGov "
                            f"in {portal_origin}"
                        ) from error
                    if isinstance(results, str):
                        try:
                            results = json.loads(results)
                        except json.JSONDecodeError as error:
                            raise NavigationError(
                                f"Risposta JSON annidata non valida dalla ricerca "
                                f"J-CityGov in {portal_origin}"
                            ) from error
                    if not isinstance(results, list):
                        LOGGER.warning(
                            "Risposta inattesa dalla ricerca globale J-CityGov "
                            "per '%s' in %s",
                            query,
                            portal_origin,
                        )
                        continue

                    for result in results:
                        if not isinstance(result, Mapping):
                            continue
                        title = str(result.get("titoloDocumento", "")).strip()
                        target = str(result.get("titoloTarget", "")).strip()
                        if _classify_page_link(
                            f"{title} {target}", self._scraper
                        ) != kind:
                            continue
                        result_link = str(result.get("link", "")).strip()
                        result_url = urljoin(portal_origin, result_link)
                        record_id = next(
                            (
                                value
                                for name, value in parse_qsl(
                                    urlsplit(result_url).query
                                )
                                if name.endswith(record_id_suffix)
                            ),
                            "",
                        )
                        if not record_id.isdecimal():
                            LOGGER.warning(
                                "Risultato J-CityGov senza identificativo atto "
                                "valido: %s",
                                result_url,
                            )
                            continue
                        result_url = urljoin(
                            portal_origin,
                            record_path_template.format(record_id=record_id),
                        )
                        if (
                            urlsplit(result_url).hostname != page_parts.hostname
                            or result_url in visited
                        ):
                            continue
                        visited.add(result_url)
                        if self._read_maggioli_search_result(
                            result_url,
                            title,
                            kind,
                            page_parts.hostname,
                            documents,
                        ):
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

    def _read_maggioli_search_result(
        self,
        result_url: str,
        title: str,
        kind: DocumentKind,
        portal_host: str | None,
        documents: dict[tuple[str, str], DocumentCandidate],
    ) -> bool:
        """Legge la scheda J-CityGov e verifica gli allegati PDF."""
        try:
            response = self._client.get(result_url)
        except requests.Timeout:
            LOGGER.warning(
                "Timeout leggendo il risultato J-CityGov %s; proseguo",
                result_url,
            )
            return False
        status_code = int(response.status_code)
        if status_code in {404, 410}:
            return False
        if status_code == 429:
            LOGGER.warning(
                "HTTP 429 leggendo il risultato J-CityGov %s; proseguo",
                result_url,
            )
            return False
        if status_code >= 500:
            self._record_server_error(
                status_code,
                "durante la lettura del risultato J-CityGov",
                result_url,
                kind,
            )
            return False
        if status_code >= 400:
            raise NavigationError(
                f"HTTP {status_code} durante la lettura del risultato J-CityGov "
                f"{result_url}"
            )
        final_url = str(response.url or result_url)
        if urlsplit(final_url).hostname != portal_host:
            return False
        page_html = str(response.text)
        self._page_html[final_url] = page_html
        candidates = extract_document_candidates(
            page_html,
            final_url,
            self._scraper,
            context_type=kind,
            context_title=title,
            allowed_schemes=list(
                self._http.get("allowed_url_schemes", ["http", "https"])
            ),
        )
        for candidate in candidates:
            documents[(candidate.tipo_documento, candidate.file_url)] = candidate
        if candidates:
            return True

        soup = BeautifulSoup(page_html, "html.parser")
        for anchor in soup.select(
            "a[href], iframe[src], [onclick], [data-url], [data-href]"
        ):
            label = _element_link_label(anchor)
            nearby_text = _nearby_description(anchor)
            if not _is_document_download_link(f"{label} {nearby_text}"):
                continue
            for file_url in _element_link_targets(
                anchor,
                final_url,
                list(self._http.get("allowed_url_schemes", ["http", "https"])),
            ):
                if urlsplit(file_url).hostname != portal_host:
                    continue
                try:
                    file_response = self._client.get(file_url)
                except requests.Timeout:
                    LOGGER.warning(
                        "Timeout scaricando l'allegato indicato da %s; proseguo",
                        final_url,
                    )
                    continue
                file_status = int(file_response.status_code)
                if file_status in {404, 410, 429}:
                    continue
                if file_status >= 500:
                    self._record_server_error(
                        file_status,
                        "durante la lettura dell'allegato J-CityGov",
                        file_url,
                        kind,
                    )
                    continue
                if file_status >= 400:
                    raise NavigationError(
                        f"HTTP {file_status} leggendo l'allegato J-CityGov "
                        f"{file_url}"
                    )
                final_file_url = str(file_response.url or file_url)
                content = bytes(file_response.content)
                content_type = str(
                    file_response.headers.get("Content-Type", "")
                ).casefold()
                if not _is_pdf_response(
                    final_file_url,
                    content_type,
                    content,
                    self._scraper,
                ):
                    continue
                candidate = DocumentCandidate(
                    tipo_documento=kind,
                    titolo_ufficiale=title,
                    pagina_scheda_url=final_url,
                    file_url=final_file_url,
                )
                documents[(kind, final_file_url)] = candidate
                return True
        return False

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

    def document_found_in_transparency_section(
        self,
        candidate: DocumentCandidate,
    ) -> bool:
        """Indica se il link al file è stato individuato navigando Atti generali."""
        return (candidate.tipo_documento, candidate.file_url) in (
            self._transparency_document_keys
        )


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
) -> PageContext | None:
    """Evita di scambiare pagine tematiche per schede di regolamenti."""
    kind = _classify_document(text, scraper_settings)
    if kind == "regolamento" and not _is_regulation_document(text, scraper_settings):
        return None
    if kind is not None:
        return kind
    if _contains_any_keyword(
        text,
        scraper_settings.get("regulation_section_keywords", ["regolamenti"]),
    ):
        return "regolamenti"
    return None


def _is_document_download_link(text: str) -> bool:
    """Riconosce etichette di download in una pagina già classificata."""
    return _contains_any_keyword(text, ("scarica", "download", "allegato", "pdf"))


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


def _prefer_pdf_over_signed_duplicates(
    candidates: list[DocumentCandidate],
) -> list[DocumentCandidate]:
    """Preferisce il PDF al file .p7m firmato dello stesso documento.

    Quando lo stesso documento è disponibile sia come PDF sia come involucro
    ``.p7m``, viene conservato solo il PDF: il ``.p7m`` può essere usato
    al massimo per la verifica della firma digitale, che richiede software
    locale e non è eseguita dallo scraper.
    """
    preferred: list[DocumentCandidate] = []
    for candidate in candidates:
        if not _is_signed_document_url(candidate.file_url):
            preferred.append(candidate)
            continue
        identity = (candidate.tipo_documento, _document_identity(candidate.file_url))
        if any(
            other.tipo_documento == candidate.tipo_documento
            and _document_identity(other.file_url) == _document_identity(
                candidate.file_url
            )
            for other in preferred
        ):
            LOGGER.info(
                "Preferisco il PDF al file .p7m firmato per %s: %s",
                candidate.titolo_ufficiale,
                candidate.file_url,
            )
            continue
        preferred.append(candidate)
    return preferred


def _is_signed_document_url(url: str) -> bool:
    """Riconosce i file .p7m (involucro di firma digitale) dall'URL."""
    return urlsplit(url).path.casefold().endswith(".p7m")


def _document_identity(url: str) -> str:
    """Normalizza il nome del file per confrontare PDF e .p7m equivalenti.

    Ignora anche gli identificativi numerici degli endpoint di download dei
    CMS (es. OpenCity ``/content/download/2449/47710/file/...`` e
    ``/ocmultibinary/download/2449/47712/4/<hash>.p7m/file/...``), che
    differiscono tra la versione PDF e quella firmata dello stesso documento.
    """
    name = urlsplit(url).path.rsplit("/", maxsplit=1)[-1].casefold()
    name = unquote(name)
    name = name.removesuffix(".p7m")
    name = name.removesuffix(".pdf")
    return re.sub(r"[^a-z0-9]+", "", name)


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
    row = anchor.find_parent("tr")
    if row is not None:
        row_text = row.get_text(" ", strip=True)
        if len(row_text) <= 500:
            return row_text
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


def _is_allowed_document_host(
    url: str,
    home_host: str | None,
    scraper_settings: Mapping[str, Any],
) -> bool:
    """Consente il sito comunale e gli host documentali fidati configurati."""
    host = (urlsplit(url).hostname or "").casefold().rstrip(".")
    if not host:
        return False
    if home_host and host == home_host.casefold().rstrip("."):
        return True

    for configured_suffix in scraper_settings.get(
        "trusted_document_host_suffixes", []
    ):
        suffix = str(configured_suffix).casefold().strip().lstrip(".").rstrip(".")
        if suffix and (host == suffix or host.endswith(f".{suffix}")):
            return True
    return False


def _title_from_url(url: str) -> str:
    """Ricava un titolo di ripiego dal nome del file."""
    name = urlsplit(url).path.rsplit("/", maxsplit=1)[-1]
    return name.rsplit(".", maxsplit=1)[0].replace("_", " ").replace("-", " ")


def _extract_internal_search_forms(
    soup: BeautifulSoup,
    page_url: str,
    home_host: str | None,
) -> list[_InternalSearchForm]:
    """Individua form GET e POST interni che espongono un campo di ricerca."""
    forms: list[_InternalSearchForm] = []
    search_terms = ("search", "cerca", "ricerca", "query", "keyword", "term")
    for form in soup.select("form"):
        action_url = urljoin(page_url, str(form.get("action", "")).strip() or page_url)
        if not _same_host(action_url, home_host):
            continue
        method = str(form.get("method", "get")).casefold()
        if method not in {"get", "post"}:
            continue

        search_input = None
        for input_element in form.select("input"):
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
        query_field = str(search_input.get("name", "")).strip()
        postback_target: str | None = None
        postback_argument: str | None = None
        multipart = False
        if not query_field and method == "post":
            query_field = next(
                (
                    name
                    for name, _ in hidden_fields
                    if name.casefold().endswith("btnsearch_hidden")
                ),
                "",
            )
        if method == "post" and query_field.casefold().endswith(
            "btnsearch_hidden"
        ):
            postback_field = next(
                (
                    input_element
                    for input_element in form.select('input[type="hidden"][name]')
                    if str(input_element.get("name", "")).strip() == query_field
                ),
                None,
            )
            if postback_field is not None:
                postback_target = str(postback_field.get("id", "")).strip() or None
            postback_argument = '{"type":"search_start"}'
            multipart = True
        if not query_field:
            continue
        forms.append(
            _InternalSearchForm(
                action_url=action_url,
                query_field=query_field,
                hidden_fields=hidden_fields,
                method=method,
                postback_target=postback_target,
                postback_argument=postback_argument,
                multipart=multipart,
            )
        )
    return forms


def _maggioli_grid_urls(soup: BeautifulSoup, page_url: str) -> list[str]:
    """Ricava l'URL della griglia J-CityGov dal menu caricato via AJAX."""
    current_page = next(
        (
            value
            for name, value in parse_qsl(urlsplit(page_url).query)
            if name.endswith("_current-page")
        ),
        "",
    )
    if not current_page:
        return []

    grid_urls: list[str] = []
    for element in soup.select("[data-mainurl][data-idmenuitem]"):
        menu_item_id = str(element.get("data-idmenuitem", "")).strip()
        main_url = str(element.get("data-mainurl", "")).strip()
        if menu_item_id != current_page or not main_url:
            continue
        grid_url = urljoin(
            page_url,
            f"{main_url.rstrip('/')}/{menu_item_id}",
        )
        if grid_url not in grid_urls:
            grid_urls.append(grid_url)
    return grid_urls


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

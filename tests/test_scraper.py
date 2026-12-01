"""Test offline del modulo di ricerca e download dei documenti."""

import csv
import hashlib
import json
import logging
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from pypdf import PdfWriter

from src.common.settings import load_settings
from src.scraper.main import ScraperError, build_parser, load_communities, run_scraper
from src.scraper.metadata import (
    build_document_metadata,
    extract_page_metadata,
)
from src.scraper.models import (
    Community,
    CommunityResult,
    DocumentCandidate,
    DocumentKind,
)
from src.scraper.navigation import SiteNavigator, extract_document_candidates
from src.scraper.pdf_utils import detect_pdf_language
from src.scraper.reports import build_markdown_report, build_summary
from src.scraper.storage import save_document

_SCRAPER_SETTINGS = {
    "document_extensions": [".pdf", ".p7m"],
    "statute_keywords": ["statuto comunale", "statuto", "gemeindesatzung"],
    "statute_excluded_keywords": [
        "bozza",
        "entwurf",
        "avvio del procedimento",
        "vigili del fuoco",
        "vv ff",
        "vvf",
        "consorzio dei comuni",
    ],
    "referendum_keywords": [
        "referendum",
        "partecipazione",
        "consultazione popolare",
        "volksbefragung",
        "volksabstimmung",
        "buergerbeteiligung",
    ],
    "regulation_excluded_keywords": [
        "domanda di partecipazione",
        "selezione pubblica",
        "concorso",
        "bando di concorso",
    ],
    "regulation_document_keywords": [
        "regolamento",
        "verordnung",
        "gemeindeverordnung",
    ],
    "italian_language_markers": ["statuto", "comune", "regolamento"],
    "german_language_markers": ["gemeinde", "verordnung", "gemeinderat"],
    "max_pdf_pages_for_language_check": 3,
    "max_filename_length": 100,
    "statute_filename": "Statuto",
    "pdf_extension": ".pdf",
    "signed_pdf_extension": ".pdf.p7m",
    "metadata_suffix": ".meta.json",
    "partial_suffix": ".partial",
    "error_log_filename": "scraper_error.log",
    "summary_filename": "scraper_summary.json",
    "report_filename": "scraper_report.md",
    "known_paths": [],
    "max_document_link_depth": 2,
    "language_codes": {"italian": ["it"], "german": ["de", "deu"]},
}


def _community() -> Community:
    return Community(
        codice_istat="22001",
        comune="Comune di Prova",
        comunita_di_valle="Valle di Prova",
        url_sito_ufficiale="https://comune.example.it/",
        slug="comunediprova",
    )


def _candidate(
    kind: DocumentKind,
    title: str,
    file_url: str,
) -> DocumentCandidate:
    return DocumentCandidate(
        tipo_documento=kind,
        titolo_ufficiale=title,
        pagina_scheda_url="https://comune.example.it/documenti",
        file_url=file_url,
    )


def _make_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_extract_document_candidates_finds_statute_and_referendum_regulation() -> None:
    html = """
    <html><body>
      <a href="/files/statuto-vigente.pdf">Statuto comunale vigente</a>
      <a href="/files/regolamento-referendum.pdf">
        Regolamento sui referendum e la partecipazione popolare
      </a>
      <a href="/files/bozza-statuto.pdf">Bozza dello Statuto comunale</a>
      <a href="/files/regolamento-cimiteriale.pdf">Regolamento cimiteriale</a>
      <div>Consultazione popolare <a href="/files/consultazione.pdf">Scarica</a></div>
    </body></html>
    """

    documents = extract_document_candidates(
        html,
        "https://comune.example.it/atti",
        _SCRAPER_SETTINGS,
    )

    assert [(item.tipo_documento, item.titolo_ufficiale) for item in documents] == [
        ("statuto", "Statuto comunale vigente"),
        (
            "regolamento",
            "Regolamento sui referendum e la partecipazione popolare",
        ),
        ("regolamento", "Consultazione popolare Scarica"),
    ]
    assert (
        documents[0].file_url == "https://comune.example.it/files/statuto-vigente.pdf"
    )


def test_extract_document_candidates_rejects_non_target_participation_documents() -> None:
    html = """
    <html><body>
      <a href="/files/domanda.pdf">
        Domanda partecipazione selezione pubblica assistente tecnico
      </a>
      <a href="/files/domanda-amministrativo.pdf">
        Domanda partecipazione selezione pubblica assistente amministrativo contabile
      </a>
      <a href="/files/assistenza.pdf">
        Regolamento interventi e compartecipazione spese
      </a>
      <a href="/files/partecipazione.pdf">
        Regolamento per la partecipazione dei cittadini
      </a>
      <a href="/files/vigili.pdf">
        Statuto del Corpo dei Vigili del Fuoco Volontari
      </a>
      <a href="/files/vigili-abbreviated.pdf">
        Statuto Corpo dei VV.FF. Volontari
      </a>
    </body></html>
    """

    documents = extract_document_candidates(
        html,
        "https://comune.example.it/atti",
        _SCRAPER_SETTINGS,
    )

    assert [
        (item.tipo_documento, item.titolo_ufficiale) for item in documents
    ] == [
        ("regolamento", "Regolamento per la partecipazione dei cittadini"),
    ]


def test_extract_page_metadata_reads_modification_date_and_approval_details() -> None:
    html = """
    <html><body>
      <p>Ultimo aggiornamento: 15/04/2024</p>
      <p>Approvato con deliberazione del Consiglio comunale n. 12 del 4 marzo 2022.</p>
    </body></html>
    """

    metadata = extract_page_metadata(html)

    assert metadata["data_ultima_modifica_pagina"] == "2024-04-15"
    assert metadata["estremi_approvazione"] == (
        "deliberazione del Consiglio comunale n. 12 del 4 marzo 2022"
    )


def test_load_communities_requires_official_url_column(tmp_path: Path) -> None:
    csv_path = tmp_path / "comuni.csv"
    csv_path.write_text(
        "codice_istat,comune,comunita_di_valle\n22001,Comune,Valle\n",
        encoding="utf-8",
    )

    with pytest.raises(ScraperError, match="eseguire prima url_finder"):
        load_communities(csv_path)


def test_save_document_writes_expected_meta_json_structure(tmp_path: Path) -> None:
    community = _community()
    candidate = _candidate(
        "statuto",
        "Statuto comunale",
        "https://comune.example.it/statuto.pdf",
    )
    metadata = build_document_metadata(
        community,
        candidate,
        {
            "data_ultima_modifica_pagina": "2024-04-15",
            "estremi_approvazione": "Deliberazione n. 12 del 4 marzo 2022",
        },
        data_download="2024-04-16T10:00:00+00:00",
        hash_sha256=hashlib.sha256(b"pdf fixture").hexdigest(),
        lingua_rilevata="bilingue_it_de",
    )
    metadata["estensione_file"] = ".pdf"
    settings = dict(_SCRAPER_SETTINGS)

    saved = save_document(
        b"pdf fixture",
        metadata,
        tmp_path / "downloads",
        settings,
        force=False,
    )

    metadata_path = tmp_path / "downloads" / community.slug / "Statuto.meta.json"
    stored = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert {
        "codice_istat",
        "comune",
        "comunita_di_valle",
        "slug",
        "tipo_documento",
        "titolo_ufficiale",
        "pagina_scheda_url",
        "file_url",
        "data_ultima_modifica_pagina",
        "estremi_approvazione",
        "lingua_rilevata",
        "data_download",
        "hash_sha256",
        "stato",
    }.issubset(stored)
    assert stored["stato"] == "scaricato"
    assert stored["nome_file"] == "Statuto.pdf"
    assert saved["lingua_rilevata"] == "bilingue_it_de"
    assert (metadata_path.parent / "Statuto.pdf").read_bytes() == b"pdf fixture"
    assert not list(metadata_path.parent.glob("*.partial"))

    unchanged = save_document(
        b"pdf fixture",
        metadata,
        tmp_path / "downloads",
        settings,
        force=False,
    )
    forced = save_document(
        b"pdf fixture",
        metadata,
        tmp_path / "downloads",
        settings,
        force=True,
    )
    assert unchanged["stato"] == "invariato"
    assert forced["stato"] == "aggiornato"


def test_pdf_language_check_reports_bilingual_and_german_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakePage:
        def __init__(self, text: str) -> None:
            self._text = text

        def extract_text(self) -> str:
            return self._text

    class FakeReader:
        def __init__(self, stream: BytesIO, strict: bool = False) -> None:
            self.pages = [FakePage("Statuto Gemeinde Verordnung")]

    monkeypatch.setattr("src.scraper.pdf_utils.PdfReader", FakeReader)
    content = b"%PDF-1.4\n%%EOF"

    assert detect_pdf_language(content, _SCRAPER_SETTINGS) == ("bilingue_it_de", None)
    monkeypatch.setattr(
        "src.scraper.pdf_utils.PdfReader",
        lambda stream, strict=False: SimpleNamespace(
            pages=[FakePage("Gemeinde Verordnung")]
        ),
    )
    language, anomaly = detect_pdf_language(content, _SCRAPER_SETTINGS)
    assert language == "de"
    assert anomaly is not None
    monkeypatch.setattr(
        "src.scraper.pdf_utils.PdfReader",
        lambda stream, strict=False: SimpleNamespace(pages=[FakePage("")]),
    )
    assert detect_pdf_language(content, _SCRAPER_SETTINGS) == ("it", None)


def test_pdf_language_check_scans_more_than_three_pages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakePage:
        def __init__(self, text: str) -> None:
            self._text = text

        def extract_text(self) -> str:
            return self._text

    pages = [FakePage("") for _ in range(4)]
    pages[3] = FakePage("Articolo 1")
    monkeypatch.setattr(
        "src.scraper.pdf_utils.PdfReader",
        lambda stream, strict=False: SimpleNamespace(pages=pages),
    )

    assert detect_pdf_language(
        b"%PDF-1.4\n%%EOF",
        load_settings()["scraper"],
    ) == ("it", None)


@pytest.mark.parametrize(
    ("host", "path", "file_name"),
    [
        (
            "www.comune.primierosanmartinodicastrozza.tn.it",
            (
                "/Amministrazione/Documenti-e-dati/Documenti-funzionamento-interno/"
                "Statuto-Stemma-e-Gonfalone"
            ),
            "14+dd+28.03.2022+Statuto.pdf",
        ),
        (
            "www.comune.samone.tn.it",
            (
                "/Amministrazione/Documenti-e-dati/Documenti-funzionamento-interno/"
                "Statuto-comunale"
            ),
            "Statuto_comunale_SAMONE.pdf",
        ),
    ],
)
def test_navigator_uses_host_specific_statute_routes(
    host: str,
    path: str,
    file_name: str,
) -> None:
    home_url = f"https://{host}/"
    statute_page = f"https://{host}{path}"
    page_html = (
        f'<html><body><h1>Statuto comunale</h1><a href="/files/{file_name}">'
        "Statuto comunale</a></body></html>"
    )
    responses = {
        home_url: SimpleNamespace(
            status_code=200,
            url=home_url,
            content=b"<html><body>Comune</body></html>",
            text="<html><body>Comune</body></html>",
            headers={"Content-Type": "text/html"},
        ),
        statute_page: SimpleNamespace(
            status_code=200,
            url=statute_page,
            content=page_html.encode(),
            text=page_html,
            headers={"Content-Type": "text/html"},
        ),
    }
    client = Mock()
    client.get.side_effect = lambda url: responses.get(
        url,
        SimpleNamespace(status_code=404, url=url, content=b"", text="", headers={}),
    )
    settings = load_settings()
    settings["scraper"]["known_paths"] = [
        route
        for route in settings["scraper"]["known_paths"]
        if route.get("host") == host
    ]
    community = Community(
        codice_istat="22246",
        comune="Comune",
        comunita_di_valle="Valle",
        url_sito_ufficiale=home_url,
        slug="comune",
    )

    documents = SiteNavigator(settings, client).find_documents(community)

    assert len(documents) == 1
    assert documents[0].tipo_documento == "statuto"
    assert documents[0].file_url == f"https://{host}/files/{file_name}"
    assert statute_page in [call.args[0] for call in client.get.call_args_list]


def test_navigator_returns_only_the_best_matching_statute() -> None:
    home_url = "https://comune.example.it/"
    home_html = """
    <html><body>
      <a href="/files/vigili.pdf">Statuto del Corpo dei Vigili del Fuoco</a>
      <a href="/files/older.pdf">Statuto</a>
      <a href="/files/current.pdf">Statuto comunale vigente</a>
    </body></html>
    """
    client = Mock()
    client.get.return_value = SimpleNamespace(
        status_code=200,
        url=home_url,
        content=home_html.encode(),
        text=home_html,
        headers={"Content-Type": "text/html"},
    )
    settings = load_settings()
    settings["scraper"]["known_paths"] = []

    documents = SiteNavigator(settings, client).find_documents(_community())

    assert len(documents) == 1
    assert documents[0].titolo_ufficiale == "Statuto comunale vigente"


def test_navigator_follows_document_links_to_pdf_endpoints() -> None:
    home_url = "https://comune.example.it/"
    statute_page = "https://comune.example.it/statuto"
    regulation_page = "https://comune.example.it/referendum"
    statute_file = "https://comune.example.it/download/statuto"
    regulation_file = "https://comune.example.it/download/referendum"
    regulations_section = "https://comune.example.it/regolamenti"
    signature_page = "https://comune.example.it/regolamenti/raccolta-firme"
    responses = {
        home_url: SimpleNamespace(
            status_code=200,
            url=home_url,
            content=b"<html><body>"
            b'<a href="/amministrazione">Amministrazione</a>'
            b'<a href="/raccolta-firme">Raccolta firme per referendum</a>'
            b'<a href="/statuto">Statuto comunale vigente</a>'
            b'<a href="/referendum">Regolamento per referendum</a>'
            b"</body></html>",
            text=(
                '<html><body><a href="/amministrazione">Amministrazione</a>'
                '<a href="/raccolta-firme">Raccolta firme per referendum</a>'
                '<a href="/statuto">Statuto comunale vigente</a>'
                '<a href="/referendum">Regolamento per referendum</a></body></html>'
            ),
            headers={"Content-Type": "text/html"},
        ),
        regulations_section: SimpleNamespace(
            status_code=200,
            url=regulations_section,
            content=(
                b"<html><body><div><a href='/regolamenti/raccolta-firme'>"
                b"Raccolta firme per referendum</a></div></body></html>"
            ),
            text=(
                "<html><body><div><a href='/regolamenti/raccolta-firme'>"
                "Raccolta firme per referendum</a></div></body></html>"
            ),
            headers={"Content-Type": "text/html"},
        ),
        statute_page: SimpleNamespace(
            status_code=200,
            url=statute_page,
            content=b"<html><body><div><h1>Statuto comunale</h1>"
            b'<a href="/download/statuto">Scarica</a></div></body></html>',
            text=(
                "<html><body><div><h1>Statuto comunale</h1>"
                '<a href="/download/statuto">Scarica</a></div></body></html>'
            ),
            headers={"Content-Type": "text/html"},
        ),
        regulation_page: SimpleNamespace(
            status_code=200,
            url=regulation_page,
            content=b"<html><body><div><h1>Regolamento per referendum</h1>"
            b'<a href="/download/referendum">Scarica</a></div></body></html>',
            text=(
                "<html><body><div><h1>Regolamento per referendum</h1>"
                '<a href="/download/referendum">Scarica</a></div></body></html>'
            ),
            headers={"Content-Type": "text/html"},
        ),
        statute_file: SimpleNamespace(
            status_code=200,
            url=statute_file,
            content=b"pdf",
            text="",
            headers={"Content-Type": "application/pdf"},
        ),
        regulation_file: SimpleNamespace(
            status_code=200,
            url=regulation_file,
            content=b"pdf",
            text="",
            headers={"Content-Type": "application/pdf"},
        ),
    }
    client = Mock()
    client.get.side_effect = lambda url: responses.get(
        url,
        SimpleNamespace(status_code=404, url=url, content=b"", text="", headers={}),
    )
    settings = {
        "http": {"allowed_url_schemes": ["http", "https"]},
        "scraper": {
            **_SCRAPER_SETTINGS,
            "known_paths": [{"path": "/regolamenti", "context": "regolamenti"}],
        },
    }

    documents = SiteNavigator(settings, client).find_documents(_community())

    assert {(item.tipo_documento, item.file_url) for item in documents} == {
        ("statuto", statute_file),
        ("regolamento", regulation_file),
    }
    assert "https://comune.example.it/amministrazione" not in [
        call.args[0] for call in client.get.call_args_list
    ]
    assert "https://comune.example.it/raccolta-firme" not in [
        call.args[0] for call in client.get.call_args_list
    ]
    assert signature_page not in [call.args[0] for call in client.get.call_args_list]


def test_navigator_uses_capriana_statute_route() -> None:
    home_url = "https://www.comune.capriana.tn.it/"
    statute_page = (
        "https://www.comune.capriana.tn.it/Amministrazione/Documenti-e-dati/"
        "Documenti-funzionamento-interno/Statuto"
    )
    statute_pdf = (
        "https://www.comune.capriana.tn.it/content/download/796/13402/file/"
        "Statuto+Capriana.pdf"
    )
    page_html = (
        "<html><body><h1>Statuto</h1><div>"
        '<a href="/content/download/796/13402/file/Statuto+Capriana.pdf">'
        "Statuto Capriana</a></div></body></html>"
    )
    responses = {
        home_url: SimpleNamespace(
            status_code=200,
            url=home_url,
            content=b"<html><body>Comune di Capriana</body></html>",
            text="<html><body>Comune di Capriana</body></html>",
            headers={"Content-Type": "text/html"},
        ),
        statute_page: SimpleNamespace(
            status_code=200,
            url=statute_page,
            content=page_html.encode("utf-8"),
            text=page_html,
            headers={"Content-Type": "text/html"},
        ),
    }
    client = Mock()
    client.get.side_effect = lambda url: responses.get(
        url,
        SimpleNamespace(status_code=404, url=url, content=b"", text="", headers={}),
    )
    settings = {
        "http": {"allowed_url_schemes": ["http", "https"]},
        "scraper": {
            **_SCRAPER_SETTINGS,
            "known_paths": [
                {
                    "path": (
                        "/Amministrazione/Documenti-e-dati/"
                        "Documenti-funzionamento-interno/Statuto"
                    ),
                    "context": "statuto",
                }
            ],
        },
    }
    community = Community(
        codice_istat="22040",
        comune="Capriana",
        comunita_di_valle="Valle di Fiemme",
        url_sito_ufficiale=home_url,
        slug="capriana",
    )

    documents = SiteNavigator(settings, client).find_documents(community)

    assert len(documents) == 1
    assert documents[0].tipo_documento == "statuto"
    assert documents[0].pagina_scheda_url == statute_page
    assert documents[0].file_url == statute_pdf


def test_navigator_skips_broad_transparency_tree_and_procurement_links() -> None:
    home_url = "https://comune.example.it/"
    documents_url = "https://comune.example.it/Amministrazione/Documenti-e-dati"
    acts_url = (
        "https://comune.example.it/Amministrazione-Trasparente/"
        "Disposizioni-generali/Atti-generali"
    )
    home_html = """
    <a href="/Amministrazione">Amministrazione</a>
    <a href="/Amministrazione-Trasparente">Amministrazione Trasparente</a>
    <a href="/Amministrazione-Trasparente/Bandi-di-gara-e-contratti">
      Bandi di gara e contratti
    </a>
    <a href="/Amministrazione/Documenti-e-dati">Documenti e dati</a>
    """
    acts_html = (
        "<html><body>"
        '<a href="/Amministrazione-Trasparente/Bandi-di-gara-e-contratti">'
        "Bandi di gara e contratti</a></body></html>"
    )
    responses = {
        home_url: SimpleNamespace(
            status_code=200,
            url=home_url,
            content=home_html.encode(),
            text=home_html,
            headers={"Content-Type": "text/html"},
        ),
        documents_url: SimpleNamespace(
            status_code=200,
            url=documents_url,
            content=b"<html><body>Documenti e dati</body></html>",
            text="<html><body>Documenti e dati</body></html>",
            headers={"Content-Type": "text/html"},
        ),
        acts_url: SimpleNamespace(
            status_code=200,
            url=acts_url,
            content=acts_html.encode(),
            text=acts_html,
            headers={"Content-Type": "text/html"},
        ),
    }
    client = Mock()
    client.get.side_effect = lambda url: responses.get(
        url,
        SimpleNamespace(status_code=404, url=url, content=b"", text="", headers={}),
    )
    settings = load_settings()
    settings["scraper"]["known_paths"] = [
        {
            "path": (
                "/Amministrazione-Trasparente/Disposizioni-generali/Atti-generali"
            ),
            "context": "regolamenti",
        }
    ]
    settings["scraper"]["internal_search_queries"] = {}

    SiteNavigator(settings, client).find_documents(_community())

    requested_urls = [call.args[0] for call in client.get.call_args_list]
    assert acts_url in requested_urls
    assert documents_url not in requested_urls
    assert "https://comune.example.it/Amministrazione" not in requested_urls
    assert "https://comune.example.it/Amministrazione-Trasparente" not in requested_urls
    assert (
        "https://comune.example.it/Amministrazione-Trasparente/"
        "Bandi-di-gara-e-contratti"
    ) not in requested_urls


@pytest.mark.parametrize(
    ("kind", "query", "encoded_query", "title", "page_path", "file_name"),
    [
        (
            "statuto",
            "statuto {comune}",
            "statuto+Comune+di+Prova",
            "Statuto comunale vigente",
            "documenti/statuto-comunale",
            "statuto-vigente.pdf",
        ),
        (
            "regolamento",
            "istituti di partecipazione",
            "istituti+di+partecipazione",
            "Regolamento degli istituti di partecipazione",
            "documenti/regolamento-partecipazione",
            "regolamento-partecipazione.pdf",
        ),
    ],
)
def test_navigator_uses_internal_search_when_known_paths_miss(
    kind: DocumentKind,
    query: str,
    encoded_query: str,
    title: str,
    page_path: str,
    file_name: str,
) -> None:
    home_url = "https://comune.example.it/"
    search_url = f"https://comune.example.it/content/search?SearchText={encoded_query}"
    document_page = f"https://comune.example.it/{page_path}"
    document_pdf = f"https://comune.example.it/files/{file_name}"
    home_html = (
        '<form action="/content/search" method="get">'
        '<input type="search" name="SearchText"></form>'
    )
    results_html = f'<a href="/{page_path}">{title}</a>'
    document_html = (
        f'<h1>{title}</h1><a href="/files/{file_name}">Scarica il documento</a>'
    )
    responses = {
        home_url: SimpleNamespace(
            status_code=200,
            url=home_url,
            content=home_html.encode(),
            text=home_html,
            headers={"Content-Type": "text/html"},
        ),
        search_url: SimpleNamespace(
            status_code=200,
            url=search_url,
            content=results_html.encode(),
            text=results_html,
            headers={"Content-Type": "text/html"},
        ),
        document_page: SimpleNamespace(
            status_code=200,
            url=document_page,
            content=document_html.encode(),
            text=document_html,
            headers={"Content-Type": "text/html"},
        ),
    }
    client = Mock()
    client.get.side_effect = lambda url: responses.get(
        url,
        SimpleNamespace(status_code=404, url=url, content=b"", text="", headers={}),
    )
    settings = {
        "http": {"allowed_url_schemes": ["http", "https"]},
        "scraper": {
            **_SCRAPER_SETTINGS,
            "internal_search_queries": {
                "statuto": [query] if kind == "statuto" else [],
                "regolamento": [query] if kind == "regolamento" else [],
            },
        },
    }

    documents = SiteNavigator(settings, client).find_documents(_community())

    assert len(documents) == 1
    assert documents[0].tipo_documento == kind
    assert documents[0].pagina_scheda_url == document_page
    assert documents[0].file_url == document_pdf
    assert search_url in [call.args[0] for call in client.get.call_args_list]


def test_report_markdown_contains_statistics_and_local_document_links(
    tmp_path: Path,
) -> None:
    community = _community()
    statute = {
        "tipo_documento": "statuto",
        "titolo_ufficiale": "Statuto comunale",
        "data_ultima_modifica_pagina": "2024-04-15",
        "slug": community.slug,
        "nome_file": "Statuto.pdf",
    }
    regulation = {
        "tipo_documento": "regolamento",
        "titolo_ufficiale": "Regolamento per i referendum",
        "slug": community.slug,
        "nome_file": "Regolamento_per_i_referendum.pdf",
    }
    result = CommunityResult(community, documents=[statute, regulation])
    summary = build_summary([result])

    markdown = build_markdown_report(
        [result],
        summary,
        tmp_path / "data" / "downloads",
        tmp_path / "data" / "reports",
    )

    assert "Comuni analizzati: **1**" in markdown
    assert "Statuti trovati: **1**" in markdown
    assert "Regolamenti referendum e partecipazione trovati: **1**" in markdown
    assert "[✅ Statuto](../downloads/comunediprova/Statuto.pdf)" in markdown
    assert (
        "[✅ Regolamento per i referendum]"
        "(../downloads/comunediprova/Regolamento_per_i_referendum.pdf)"
    ) in markdown
    assert "2024-04-15" in markdown


def test_run_scraper_writes_downloads_summary_and_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    csv_path = tmp_path / "comuni.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(
            ["codice_istat", "comune", "comunita_di_valle", "url_sito_ufficiale"]
        )
        writer.writerow(
            ["22001", "Comune di Prova", "Valle di Prova", "https://comune.example.it/"]
        )

    candidates = [
        _candidate(
            "statuto",
            "Statuto comunale",
            "https://comune.example.it/files/statuto.pdf",
        ),
        _candidate(
            "regolamento",
            "Regolamento per i referendum",
            "https://comune.example.it/files/referendum.pdf",
        ),
    ]
    monkeypatch.setattr(
        "src.scraper.main.SiteNavigator.find_documents",
        lambda self, community: candidates,
    )
    monkeypatch.setattr(
        "src.scraper.main.SiteNavigator.get_page_html",
        lambda self, url: "<p>Ultimo aggiornamento: 15/04/2024</p>",
    )
    pdf_content = _make_pdf()
    session = Mock(spec=requests.Session)
    session.get.side_effect = [
        SimpleNamespace(
            status_code=200,
            url=candidate.file_url,
            content=pdf_content,
            headers={"Content-Type": "application/pdf"},
        )
        for candidate in candidates
    ]
    settings = {
        "paths": {
            "comuni_list": str(csv_path),
            "downloads_dir": str(tmp_path / "data" / "downloads"),
            "reports_dir": str(tmp_path / "data" / "reports"),
        },
        "http": {
            "user_agent": "offline-test",
            "request_timeout_sec": 1,
            "delay_between_requests_sec": 0,
            "allowed_url_schemes": ["http", "https"],
        },
        "scraper": dict(_SCRAPER_SETTINGS),
    }

    result = run_scraper(settings, session=session)

    assert result == 0
    output_dir = tmp_path / "data" / "downloads" / "comunediprova"
    statute_meta_path = output_dir / "Statuto.meta.json"
    regulation_meta_path = output_dir / "Regolamento_per_i_referendum.meta.json"
    statute_metadata = json.loads(statute_meta_path.read_text(encoding="utf-8"))
    regulation_metadata = json.loads(regulation_meta_path.read_text(encoding="utf-8"))
    assert statute_metadata["data_ultima_modifica_pagina"] == "2024-04-15"
    assert statute_metadata["stato"] == "scaricato"
    assert len(statute_metadata["hash_sha256"]) == 64
    assert regulation_metadata["tipo_documento"] == "regolamento"
    assert (output_dir / "Statuto.pdf").read_bytes() == pdf_content

    reports_dir = tmp_path / "data" / "reports"
    summary = json.loads(
        (reports_dir / "scraper_summary.json").read_text(encoding="utf-8")
    )
    report = (reports_dir / "scraper_report.md").read_text(encoding="utf-8")
    assert summary["comuni_analizzati"] == 1
    assert summary["statuti_trovati"] == 1
    assert summary["regolamenti_referendum_trovati"] == 1
    assert "[✅ Statuto](../downloads/comunediprova/Statuto.pdf)" in report


def test_dry_run_does_not_download_or_write_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    csv_path = tmp_path / "comuni.csv"
    csv_path.write_text(
        "codice_istat,comune,comunita_di_valle,url_sito_ufficiale\n"
        "22001,Comune di Prova,Valle di Prova,https://comune.example.it/\n",
        encoding="utf-8",
    )
    candidates = [
        _candidate(
            "statuto",
            "Statuto comunale",
            "https://comune.example.it/files/statuto.pdf",
        ),
        _candidate(
            "regolamento",
            "Regolamento per i referendum",
            "https://comune.example.it/files/referendum.pdf",
        ),
    ]
    monkeypatch.setattr(
        "src.scraper.main.SiteNavigator.find_documents",
        lambda self, community: candidates,
    )
    monkeypatch.setattr(
        "src.scraper.main.SiteNavigator.get_page_html",
        lambda self, url: "<p>Ultimo aggiornamento: 15/04/2024</p>",
    )
    session = Mock(spec=requests.Session)
    settings = {
        "paths": {
            "comuni_list": str(csv_path),
            "downloads_dir": str(tmp_path / "data" / "downloads"),
            "reports_dir": str(tmp_path / "data" / "reports"),
        },
        "http": {
            "user_agent": "offline-test",
            "request_timeout_sec": 1,
            "delay_between_requests_sec": 0,
            "allowed_url_schemes": ["http", "https"],
        },
        "scraper": dict(_SCRAPER_SETTINGS),
    }

    result = run_scraper(settings, dry_run=True, session=session)

    assert result == 0
    session.get.assert_not_called()
    assert not (tmp_path / "data" / "downloads").exists()
    assert not (tmp_path / "data" / "reports").exists()


def test_quiet_suppresses_progress_but_keeps_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    csv_path = tmp_path / "comuni.csv"
    csv_path.write_text(
        "codice_istat,comune,comunita_di_valle,url_sito_ufficiale\n"
        "22001,Comune di Prova,Valle di Prova,https://comune.example.it/\n",
        encoding="utf-8",
    )
    candidate = _candidate(
        "statuto",
        "Statuto comunale",
        "https://comune.example.it/files/statuto.pdf",
    )
    monkeypatch.setattr(
        "src.scraper.main.SiteNavigator.find_documents",
        lambda self, community: [candidate],
    )
    monkeypatch.setattr(
        "src.scraper.main.SiteNavigator.get_page_html",
        lambda self, url: "<p>Ultimo aggiornamento: 15/04/2024</p>",
    )
    settings = {
        "paths": {
            "comuni_list": str(csv_path),
            "downloads_dir": str(tmp_path / "data" / "downloads"),
            "reports_dir": str(tmp_path / "data" / "reports"),
        },
        "http": {
            "user_agent": "offline-test",
            "request_timeout_sec": 1,
            "delay_between_requests_sec": 0,
            "allowed_url_schemes": ["http", "https"],
        },
        "scraper": dict(_SCRAPER_SETTINGS),
    }

    with caplog.at_level(logging.INFO):
        result = run_scraper(
            settings,
            dry_run=True,
            quiet=True,
            session=Mock(spec=requests.Session),
        )

    assert result == 1
    assert not any(record.levelno == logging.INFO for record in caplog.records)
    assert any(
        record.levelno == logging.ERROR and "regolamento" in record.message
        for record in caplog.records
    )


def test_cli_accepts_all_documented_options() -> None:
    arguments = build_parser().parse_args(
        ["-d", "-c", "--comune", "22001", "--force", "-q"]
    )

    assert arguments.dry_run
    assert arguments.continue_after_error
    assert arguments.comune == "22001"
    assert arguments.force
    assert arguments.quiet

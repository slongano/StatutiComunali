"""Test offline del modulo di ricerca e download dei documenti."""

import base64
import csv
import hashlib
import html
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
from src.scraper.downloader import download_document
from src.scraper.http_client import HttpClient, ScraperHTTPError
from src.scraper.main import (
    ScraperError,
    _is_in_transparency_acts_section,
    _process_community,
    build_parser,
    load_communities,
    run_scraper,
)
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
from src.scraper.pdf_utils import analyze_pdf_text, detect_pdf_language, validate_pdfa
from src.scraper.reports import build_markdown_report, build_summary
from src.scraper.storage import save_document

_SCRAPER_SETTINGS = {
    "document_extensions": [".pdf", ".p7m", ".doc", ".docx"],
    "statute_keywords": ["statuto comunale", "statuto", "gemeindesatzung"],
    "statute_excluded_keywords": [
        "bozza",
        "entwurf",
        "avvio del procedimento",
        "delibera approvazione",
        "deliberazione approvazione",
        "delibera giunta",
        "deliberazione giunta",
        "delibera del consiglio",
        "deliberazione del consiglio",
        "diritti del contribuente",
        "statuto speciale",
        "statuto di autonomia",
        "sonderstatut",
        "vigili del fuoco",
        "vv ff",
        "vvf",
        "consorzio dei comuni",
    ],
    "statute_warning_keywords": [
        "proposta di modifica",
        "proposte di modifica",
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
    "regulation_section_keywords": ["regolamenti"],
    "trusted_document_host_suffixes": ["trasparenza-valutazione-merito.it"],
    "italian_language_markers": ["statuto", "comune", "regolamento"],
    "german_language_markers": ["gemeinde", "verordnung", "gemeinderat"],
    "max_pdf_pages_for_language_check": 3,
    "pdfa_validator_command": "verapdf",
    "pdfa_validation_timeout_sec": 60,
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
    "max_document_link_depth": 5,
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


def test_extract_document_candidates_ignores_statute_approval_resolutions() -> None:
    html = """
    <html><body>
      <a href="/content/download/547/8357/file/STATUTO+BORGO+CHIESE+per+pubblicazione.pdf">
        STATUTO BORGO CHIESE per pubblicazione
      </a>
      <a href="/ocmultibinary/download/547/8359/7/approval.pdf/file/Delibera+21_2017.pdf">
        Delibera approvazione Statuto
      </a>
      <a href="/ocmultibinary/download/547/8359/7/provincial.pdf/file/delibera+giunta+provinciale+n.+1464.pdf">
        Scarica il file
      </a>
    </body></html>
    """

    documents = extract_document_candidates(
        html,
        "https://www.comune.borgochiese.tn.it/Amministrazione/Documenti-e-dati/"
        "Documenti-funzionamento-interno/Statuto-Comunale",
        _SCRAPER_SETTINGS,
        context_type="statuto",
        context_title="Statuto Comunale",
    )

    assert [(item.tipo_documento, item.titolo_ufficiale) for item in documents] == [
        ("statuto", "STATUTO BORGO CHIESE per pubblicazione"),
    ]
    assert documents[0].file_url == (
        "https://www.comune.borgochiese.tn.it/content/download/547/8357/file/"
        "STATUTO+BORGO+CHIESE+per+pubblicazione.pdf"
    )


def test_extract_document_candidates_prefers_explicit_statute_over_attachments() -> None:
    html = """
    <html><body>
      <a href="/files/statuto-comunale.pdf">Statuto Comune Giovo 2015</a>
      <a href="/files/modifica-articolo-2.pdf">Modifica articolo 2</a>
      <a href="/files/allegato-a.pdf">Allegato A - Planimetria del territorio</a>
    </body></html>
    """

    documents = extract_document_candidates(
        html,
        "https://comune.example.it/Amministrazione/Statuto-comunale",
        _SCRAPER_SETTINGS,
        context_type="statuto",
        context_title="Statuto comunale",
    )

    assert [item.file_url for item in documents] == [
        "https://comune.example.it/files/statuto-comunale.pdf",
    ]


def test_extract_document_candidates_keeps_proposals_for_vigency_review() -> None:
    html = """
    <html><body>
      <a href="/files/contribuente.pdf">
        Regolamento applicazione Statuto dei diritti del contribuente
      </a>
      <a href="/files/proposte.pdf">
        2026 Statuto comunale proposte di modifica
      </a>
      <a href="/files/sonderstatut.pdf">
        Statuto speciale per il Trentino-Alto Adige - Sonderstatut
      </a>
    </body></html>
    """

    documents = extract_document_candidates(
        html,
        "https://comune.example.it/atti",
        _SCRAPER_SETTINGS,
    )

    assert [(item.tipo_documento, item.titolo_ufficiale) for item in documents] == [
        ("statuto", "2026 Statuto comunale proposte di modifica"),
    ]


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
    analysis = analyze_pdf_text(content, _SCRAPER_SETTINGS)
    assert analysis.lingua_rilevata == "it"
    assert not analysis.has_searchable_text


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
    analysis = analyze_pdf_text(
        b"%PDF-1.4\n%%EOF",
        load_settings()["scraper"],
    )
    assert analysis.has_searchable_text


@pytest.mark.parametrize(
    ("extension", "content_type"),
    [
        (".doc", "application/msword"),
        (
            ".docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
    ],
)
def test_download_document_preserves_word_attachment(
    extension: str,
    content_type: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    candidate = _candidate(
        "statuto",
        "Statuto comunale",
        f"https://comune.example.it/files/statuto{extension}",
    )
    monkeypatch.setattr(
        "src.scraper.downloader.analyze_pdf_text",
        Mock(side_effect=AssertionError("Il documento Word non è un PDF")),
    )
    monkeypatch.setattr(
        "src.scraper.downloader.validate_pdfa",
        Mock(side_effect=AssertionError("Il documento Word non è un PDF")),
    )
    client = Mock()
    client.get.return_value = SimpleNamespace(
        status_code=200,
        url=candidate.file_url,
        content=b"word document",
        headers={"Content-Type": content_type},
    )

    downloaded = download_document(candidate, client, _SCRAPER_SETTINGS)

    assert downloaded.content == b"word document"
    assert downloaded.file_extension == extension
    assert downloaded.file_url == candidate.file_url
    assert downloaded.validazione_pdfa == "non_applicabile"
    assert downloaded.anomalia_formato is not None
    assert extension in downloaded.anomalia_formato

    metadata = build_document_metadata(
        _community(),
        candidate,
        {},
        hash_sha256=downloaded.hash_sha256,
        lingua_rilevata=downloaded.lingua_rilevata,
    )
    metadata["estensione_file"] = downloaded.file_extension
    saved = save_document(
        downloaded.content,
        metadata,
        tmp_path / "downloads",
        _SCRAPER_SETTINGS,
        force=False,
    )
    expected_filename = f"Statuto{extension}"
    assert saved["nome_file"] == expected_filename
    assert (
        tmp_path / "downloads" / _community().slug / expected_filename
    ).read_bytes() == b"word document"


def test_validate_pdfa_reports_non_compliant_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = """<?xml version="1.0"?>
    <report><jobs><job>
    <validationReport profileName="PDF/A-1b validation profile" isCompliant="true"/>
    <validationReport profileName="PDF/A-2b validation profile" isCompliant="false">
    <details passedRules="101" failedRules="2"/>
    </validationReport></job></jobs></report>"""
    runner = Mock(return_value=SimpleNamespace(stdout=report, stderr="", returncode=0))
    monkeypatch.setattr(
        "src.scraper.pdf_utils.shutil.which", lambda _: "/usr/bin/verapdf"
    )
    monkeypatch.setattr(
        "src.scraper.pdf_utils._extract_pdf_payload",
        lambda content: content,
    )
    monkeypatch.setattr("src.scraper.pdf_utils.subprocess.run", runner)

    status, warning = validate_pdfa(_make_pdf(), _SCRAPER_SETTINGS)

    assert status == "non_conforme"
    assert warning is not None
    assert "PDF/A-2b" in warning
    assert "regole non superate: 2" in warning
    assert runner.call_args.args[0][1:7] == [
        "--format",
        "xml",
        "--flavour",
        "0",
        "--loglevel",
        "0",
    ]


def test_validate_pdfa_reports_compliant_document(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    report = """<report><jobs><job><validationReport
    profileName="PDF/A-2b validation profile" isCompliant="true"/>
    </job></jobs></report>"""
    runner = Mock(return_value=SimpleNamespace(stdout=report, stderr="", returncode=0))
    monkeypatch.setattr(
        "src.scraper.pdf_utils.shutil.which", lambda _: "/usr/bin/verapdf"
    )
    monkeypatch.setattr(
        "src.scraper.pdf_utils._extract_pdf_payload",
        lambda content: content,
    )
    monkeypatch.setattr("src.scraper.pdf_utils.subprocess.run", runner)

    status, warning = validate_pdfa(_make_pdf(), _SCRAPER_SETTINGS)

    assert status == "conforme"
    assert warning is None


def test_validate_pdfa_warns_when_verapdf_is_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "src.scraper.pdf_utils.shutil.which",
        lambda command: None,
    )

    status, warning = validate_pdfa(_make_pdf(), _SCRAPER_SETTINGS)

    assert status == "non_verificabile"
    assert warning is not None
    assert "non disponibile" in warning


@pytest.mark.parametrize(
    ("page_url", "expected"),
    [
        (
            (
                "https://comune.example.it/Amministrazione-Trasparente/"
                "Disposizioni-generali/Atti-generali"
            ),
            True,
        ),
        (
            (
                "https://comune.example.it/Amministrazione/Documenti-e-dati/"
                "Documenti-funzionamento-interno/Statuto-comunale"
            ),
            False,
        ),
    ],
)
def test_statute_location_matches_expected_transparency_section(
    page_url: str,
    expected: bool,
) -> None:
    assert _is_in_transparency_acts_section(page_url) is expected


def test_lavis_attigi_generali_detail_is_recognized_from_portal_category() -> None:
    page_url = (
        "https://servizionline.example.it/cmslavis/portale/trasparenza/"
        "trasparenzaamministrativadettaglio.aspx?CP=3&CDOC=677"
    )

    assert _is_in_transparency_acts_section(
        page_url,
        "<h2>Atti generali</h2>",
    )


def test_maggioli_statute_category_counts_as_transparency_acts_section() -> None:
    page_html = (
        "<div>Categoria ATTI GENERALI</div>"
        "<div>Sottocategoria STATUTI E LEGGI REGIONALI</div>"
    )

    assert _is_in_transparency_acts_section(
        "https://borgo.trasparenza-valutazione-merito.it/"
        "web/trasparenza/papca-g/-/papca/display/9518913",
        page_html,
    )


def test_process_community_flags_non_immediate_and_proposed_statutes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    community = Community(
        codice_istat="22103",
        comune="Lavis",
        comunita_di_valle="Comunità Rotaliana-Königsberg",
        url_sito_ufficiale="https://www.comune.lavis.tn.it/it",
        slug="lavis",
    )
    candidate = DocumentCandidate(
        tipo_documento="statuto",
        titolo_ufficiale="2026 Statuto comunale proposte di modifica",
        pagina_scheda_url=(
            "https://servizionline.example.it/cmslavis/portale/trasparenza/"
            "trasparenzaamministrativadettaglio.aspx?CP=3&CDOC=677"
        ),
        file_url="https://servizionline.example.it/getfile.aspx?ref=2616",
    )
    navigator = Mock()
    navigator.find_documents.return_value = [candidate]
    navigator.technical_errors = []
    navigator.unverified_document_kinds = set()
    navigator.transparency_section_configured = True
    navigator.transparency_section_checked = True
    navigator.document_found_in_transparency_section.return_value = False
    navigator.get_page_html.return_value = "<h2>Atti generali</h2>"
    monkeypatch.setattr(
        "src.scraper.main._process_candidate",
        lambda *args, **kwargs: ({}, []),
    )
    settings = {
        "scraper": {
            **_SCRAPER_SETTINGS,
            "discovery_warnings": {
                "lavis": "Il reperimento dello statuto non è immediato."
            },
        }
    }

    result = _process_community(
        community,
        navigator,
        Mock(),
        settings,
        tmp_path,
        dry_run=True,
        force=False,
    )

    assert any("non è immediato" in anomaly for anomaly in result.anomalies)
    assert any("proposta di modifica" in anomaly for anomaly in result.anomalies)
    assert not any(
        "reperito fuori dalla sezione Amministrazione Trasparente" in anomaly
        for anomaly in result.anomalies
    )


def test_process_community_checks_transparency_for_statute_and_regulation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    candidates = [
        DocumentCandidate(
            tipo_documento="statuto",
            titolo_ufficiale="Statuto comunale",
            pagina_scheda_url="https://comune.example.it/statuto",
            file_url="https://comune.example.it/files/statuto.pdf",
        ),
        DocumentCandidate(
            tipo_documento="regolamento",
            titolo_ufficiale="Regolamento per referendum",
            pagina_scheda_url="https://comune.example.it/regolamento",
            file_url="https://comune.example.it/files/regolamento.pdf",
        ),
    ]
    navigator = Mock()
    navigator.find_documents.return_value = candidates
    navigator.technical_errors = []
    navigator.unverified_document_kinds = set()
    navigator.transparency_section_configured = True
    navigator.transparency_section_checked = True
    navigator.document_found_in_transparency_section.return_value = False
    navigator.get_page_html.return_value = "<h1>Documento</h1>"
    monkeypatch.setattr(
        "src.scraper.main._process_candidate",
        lambda *args, **kwargs: ({}, []),
    )

    result = _process_community(
        _community(),
        navigator,
        Mock(),
        {"scraper": _SCRAPER_SETTINGS},
        tmp_path,
        dry_run=True,
        force=False,
    )

    assert len(result.anomalies) == 2
    assert any("Statuto comunale reperito fuori" in item for item in result.anomalies)
    assert any(
        "Regolamento su referendum o partecipazione popolare reperito fuori" in item
        for item in result.anomalies
    )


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


@pytest.mark.parametrize(
    ("host", "community_name", "slug", "statute_path", "pdf_path", "title"),
    [
        (
            "www.comune.pergine.tn.it",
            "Pergine Valsugana",
            "perginevalsugana",
            (
                "/Amministrazione/Documenti-e-dati/"
                "Documenti-funzionamento-interno/Statuto-Comune-di-Pergine"
            ),
            (
                "/content/download/2262/39856/file/"
                "Statuto+del+Comune+di+Pergine+Valsugana.pdf"
            ),
            "Statuto del Comune di Pergine Valsugana",
        ),
        (
            "www.comune.ronzone.tn.it",
            "Ronzone",
            "ronzone",
            (
                "/Amministrazione/Documenti-e-dati/"
                "Documenti-funzionamento-interno/Statuto-del-Comune-di-Ronzone"
            ),
            "/content/download/792/13333/file/STATUTO+di+RONZONE.pdf",
            "STATUTO di RONZONE",
        ),
    ],
)
def test_navigator_finds_statute_through_homepage_search(
    host: str,
    community_name: str,
    slug: str,
    statute_path: str,
    pdf_path: str,
    title: str,
) -> None:
    home_url = f"https://{host}/"
    statute_url = f"https://{host}{statute_path}"
    search_url = f"https://{host}/search?SearchText=statuto+comunale"
    page_html = f"""
    <html><body>
      <h1>{title}</h1>
      <a href="/dataset/statuto.json">Statuto comunale - dataset JSON</a>
      <a href="/dataset/statuto.csv">Statuto comunale - dataset CSV</a>
      <a href="{pdf_path}">{title}</a>
    </body></html>
    """
    results_html = f'<a href="{statute_path}">{title}</a>'
    responses = {
        home_url: SimpleNamespace(
            status_code=200,
            url=home_url,
            content=(
                b'<form action="/search" method="get">'
                b'<input type="search" name="SearchText"></form>'
            ),
            text=(
                '<form action="/search" method="get">'
                '<input type="search" name="SearchText"></form>'
            ),
            headers={"Content-Type": "text/html"},
        ),
        search_url: SimpleNamespace(
            status_code=200,
            url=search_url,
            content=results_html.encode(),
            text=results_html,
            headers={"Content-Type": "text/html"},
        ),
        statute_url: SimpleNamespace(
            status_code=200,
            url=statute_url,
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
    settings = {
        "http": {"allowed_url_schemes": ["http", "https"]},
        "scraper": {
            **_SCRAPER_SETTINGS,
            "known_paths": [
                {
                    "path": (
                        "/Amministrazione-Trasparente/"
                        "Disposizioni-generali/Atti-generali"
                    ),
                    "context": "regolamenti",
                }
            ],
            "internal_search_queries": {
                "statuto": ["statuto comunale"],
                "regolamento": [],
            },
        },
    }
    community = Community(
        codice_istat="22000",
        comune=community_name,
        comunita_di_valle="Valle di Prova",
        url_sito_ufficiale=home_url,
        slug=slug,
    )

    documents = SiteNavigator(settings, client).find_documents(community)

    assert len(documents) == 1
    assert documents[0].tipo_documento == "statuto"
    assert documents[0].titolo_ufficiale == title
    assert documents[0].file_url == f"https://{host}{pdf_path}"
    requested_urls = [call.args[0] for call in client.get.call_args_list]
    transparency_url = (
        f"https://{host}/Amministrazione-Trasparente/"
        "Disposizioni-generali/Atti-generali"
    )
    assert requested_urls.index(search_url) < requested_urls.index(transparency_url)
    assert statute_url in requested_urls


def test_navigator_checks_transparency_section_after_search_finds_both_types() -> None:
    home_url = "https://comune.example.it/"
    statute_search_url = "https://comune.example.it/search?SearchText=statuto"
    regulation_search_url = (
        "https://comune.example.it/search?SearchText=regolamento+referendum"
    )
    transparency_url = (
        "https://comune.example.it/Amministrazione-Trasparente/"
        "Disposizioni-generali/Atti-generali"
    )

    def response(url: str, html: str) -> SimpleNamespace:
        return SimpleNamespace(
            status_code=200,
            url=url,
            content=html.encode(),
            text=html,
            headers={"Content-Type": "text/html"},
        )

    responses = {
        home_url: response(
            home_url,
            '<form action="/search" method="get">'
            '<input type="search" name="SearchText"></form>',
        ),
        statute_search_url: response(
            statute_search_url,
            '<a href="/files/statuto.pdf">Statuto comunale</a>',
        ),
        regulation_search_url: response(
            regulation_search_url,
            '<a href="/files/regolamento.pdf">'
            "Regolamento per referendum</a>",
        ),
        transparency_url: response(
            transparency_url,
            '<a href="/files/statuto.pdf">Statuto comunale</a>'
            '<a href="/files/regolamento.pdf">Regolamento per referendum</a>',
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
                        "/Amministrazione-Trasparente/"
                        "Disposizioni-generali/Atti-generali"
                    ),
                    "context": "regolamenti",
                }
            ],
            "internal_search_queries": {
                "statuto": ["statuto"],
                "regolamento": ["regolamento referendum"],
            },
        },
    }

    navigator = SiteNavigator(settings, client)
    documents = navigator.find_documents(_community())

    assert {document.tipo_documento for document in documents} == {
        "statuto",
        "regolamento",
    }
    requested_urls = [call.args[0] for call in client.get.call_args_list]
    assert transparency_url in requested_urls
    assert navigator.transparency_section_checked
    assert navigator.document_found_in_transparency_section(documents[0])
    assert navigator.document_found_in_transparency_section(documents[1])


def test_navigator_treats_transparency_route_404_as_checked_absence() -> None:
    community = _community()
    home_html = (
        '<a href="/files/statuto.pdf">Statuto comunale</a>'
        '<a href="/files/referendum.pdf">Regolamento per referendum</a>'
    )
    transparency_url = (
        "https://comune.example.it/Amministrazione-Trasparente/"
        "Disposizioni-generali/Atti-generali"
    )
    responses = {
        community.url_sito_ufficiale: SimpleNamespace(
            status_code=200,
            url=community.url_sito_ufficiale,
            content=home_html.encode(),
            text=home_html,
            headers={"Content-Type": "text/html"},
        ),
        transparency_url: SimpleNamespace(
            status_code=404,
            url=transparency_url,
            content=b"",
            text="",
            headers={},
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
                        "/Amministrazione-Trasparente/"
                        "Disposizioni-generali/Atti-generali"
                    ),
                    "context": "regolamenti",
                }
            ],
        },
    }
    navigator = SiteNavigator(settings, client)

    documents = navigator.find_documents(community)

    assert {document.tipo_documento for document in documents} == {
        "statuto",
        "regolamento",
    }
    assert navigator.transparency_section_checked
    assert not any(
        navigator.document_found_in_transparency_section(document)
        for document in documents
    )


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


def test_navigator_prefers_pdf_over_signed_p7m_duplicate() -> None:
    home_url = "https://comune.example.it/"
    statute_page = "https://comune.example.it/statuto"
    regulation_page = "https://comune.example.it/referendum"
    statute_pdf = "https://comune.example.it/files/statuto.pdf"
    statute_p7m = "https://comune.example.it/files/statuto.p7m"
    regulation_file = "https://comune.example.it/files/referendum.pdf"
    responses = {
        home_url: SimpleNamespace(
            status_code=200,
            url=home_url,
            content=b"<html><body>"
            b'<a href="/statuto">Statuto comunale vigente</a>'
            b'<a href="/referendum">Regolamento per referendum</a>'
            b"</body></html>",
            text=(
                '<html><body><a href="/statuto">Statuto comunale vigente</a>'
                '<a href="/referendum">Regolamento per referendum</a></body></html>'
            ),
            headers={"Content-Type": "text/html"},
        ),
        statute_page: SimpleNamespace(
            status_code=200,
            url=statute_page,
            content=b"<html><body><div><h1>Statuto comunale</h1>"
            b'<a href="/files/statuto.pdf">Scarica PDF</a>'
            b'<a href="/files/statuto.p7m">Scarica PDF firmato</a>'
            b"</div></body></html>",
            text=(
                "<html><body><div><h1>Statuto comunale</h1>"
                '<a href="/files/statuto.pdf">Scarica PDF</a>'
                '<a href="/files/statuto.p7m">Scarica PDF firmato</a>'
                "</div></body></html>"
            ),
            headers={"Content-Type": "text/html"},
        ),
        regulation_page: SimpleNamespace(
            status_code=200,
            url=regulation_page,
            content=b"<html><body><div><h1>Regolamento per referendum</h1>"
            b'<a href="/files/referendum.pdf">Scarica</a></div></body></html>',
            text=(
                "<html><body><div><h1>Regolamento per referendum</h1>"
                '<a href="/files/referendum.pdf">Scarica</a></div></body></html>'
            ),
            headers={"Content-Type": "text/html"},
        ),
        statute_pdf: SimpleNamespace(
            status_code=200,
            url=statute_pdf,
            content=b"%PDF-1.4",
            text="",
            headers={"Content-Type": "application/pdf"},
        ),
        statute_p7m: SimpleNamespace(
            status_code=200,
            url=statute_p7m,
            content=b"%PDF-1.4",
            text="",
            headers={"Content-Type": "application/pkcs7-mime"},
        ),
        regulation_file: SimpleNamespace(
            status_code=200,
            url=regulation_file,
            content=b"%PDF-1.4",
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
        "scraper": _SCRAPER_SETTINGS,
    }

    documents = SiteNavigator(settings, client).find_documents(_community())

    assert {(item.tipo_documento, item.file_url) for item in documents} == {
        ("statuto", statute_pdf),
        ("regolamento", regulation_file),
    }


def test_navigator_prefers_pdf_over_p7m_with_cms_download_urls() -> None:
    """Copia i pattern URL reali di Pergine Valsugana (OpenCity/J-CityGov)."""
    home_url = "https://comune.example.it/"
    regulation_page = "https://comune.example.it/regolamento-partecipazione"
    statute_page = "https://comune.example.it/statuto"
    statute_file = "https://comune.example.it/files/statuto.pdf"
    regulation_pdf = (
        "https://comune.example.it/content/download/2449/47710/file/"
        "Regolamento_sugli_iIstituti_di_partecipazione.pdf"
    )
    regulation_p7m = (
        "https://comune.example.it/ocmultibinary/download/2449/47712/4/"
        "080c13cc12d9e7adc2db2bb126a404c7.p7m/file/"
        "Regolamento%2Bsugli%2BiIstituti%2Bdi%2Bpartecipazione.p7m"
    )
    responses = {
        home_url: SimpleNamespace(
            status_code=200,
            url=home_url,
            content=b"<html><body>"
            b'<a href="/statuto">Statuto comunale vigente</a>'
            b'<a href="/regolamento-partecipazione">'
            b"Regolamento sugli istituti di partecipazione</a>"
            b"</body></html>",
            text=(
                '<html><body><a href="/statuto">Statuto comunale vigente</a>'
                '<a href="/regolamento-partecipazione">'
                "Regolamento sugli istituti di partecipazione</a></body></html>"
            ),
            headers={"Content-Type": "text/html"},
        ),
        statute_page: SimpleNamespace(
            status_code=200,
            url=statute_page,
            content=b"<html><body><div><h1>Statuto comunale</h1>"
            b'<a href="/files/statuto.pdf">Scarica</a></div></body></html>',
            text=(
                "<html><body><div><h1>Statuto comunale</h1>"
                '<a href="/files/statuto.pdf">Scarica</a></div></body></html>'
            ),
            headers={"Content-Type": "text/html"},
        ),
        regulation_page: SimpleNamespace(
            status_code=200,
            url=regulation_page,
            content=(
                b"<html><body><div><h1>Regolamento sugli istituti di "
                b"partecipazione</h1>"
                b'<a href="/content/download/2449/47710/file/'
                b'Regolamento_sugli_iIstituti_di_partecipazione.pdf">'
                b"Regolamento sugli iIstituti di partecipazione</a>"
                b'<a href="/ocmultibinary/download/2449/47712/4/'
                b'080c13cc12d9e7adc2db2bb126a404c7.p7m/file/'
                b'Regolamento%2Bsugli%2BiIstituti%2Bdi%2Bpartecipazione.p7m">'
                b"Regolamento sugli iIstituti di partecipazione.p7m</a>"
                b"</div></body></html>"
            ),
            text=(
                "<html><body><div><h1>Regolamento sugli istituti di "
                "partecipazione</h1>"
                '<a href="/content/download/2449/47710/file/'
                'Regolamento_sugli_iIstituti_di_partecipazione.pdf">'
                "Regolamento sugli iIstituti di partecipazione</a>"
                '<a href="/ocmultibinary/download/2449/47712/4/'
                '080c13cc12d9e7adc2db2bb126a404c7.p7m/file/'
                'Regolamento%2Bsugli%2BiIstituti%2Bdi%2Bpartecipazione.p7m">'
                "Regolamento sugli iIstituti di partecipazione.p7m</a>"
                "</div></body></html>"
            ),
            headers={"Content-Type": "text/html"},
        ),
        statute_file: SimpleNamespace(
            status_code=200,
            url=statute_file,
            content=b"%PDF-1.4",
            text="",
            headers={"Content-Type": "application/pdf"},
        ),
        regulation_pdf: SimpleNamespace(
            status_code=200,
            url=regulation_pdf,
            content=b"%PDF-1.4",
            text="",
            headers={"Content-Type": "application/pdf"},
        ),
        regulation_p7m: SimpleNamespace(
            status_code=200,
            url=regulation_p7m,
            content=b"%PDF-1.4",
            text="",
            headers={"Content-Type": "application/pkcs7-mime"},
        ),
    }
    client = Mock()
    client.get.side_effect = lambda url: responses.get(
        url,
        SimpleNamespace(status_code=404, url=url, content=b"", text="", headers={}),
    )
    settings = {
        "http": {"allowed_url_schemes": ["http", "https"]},
        "scraper": _SCRAPER_SETTINGS,
    }

    documents = SiteNavigator(settings, client).find_documents(_community())

    assert {(item.tipo_documento, item.file_url) for item in documents} == {
        ("statuto", statute_file),
        ("regolamento", regulation_pdf),
    }


def test_navigator_keeps_p7m_when_no_pdf_duplicate_exists() -> None:
    home_url = "https://comune.example.it/"
    statute_page = "https://comune.example.it/statuto"
    regulation_page = "https://comune.example.it/referendum"
    statute_p7m = "https://comune.example.it/files/statuto.p7m"
    regulation_file = "https://comune.example.it/files/referendum.pdf"
    responses = {
        home_url: SimpleNamespace(
            status_code=200,
            url=home_url,
            content=b"<html><body>"
            b'<a href="/statuto">Statuto comunale vigente</a>'
            b'<a href="/referendum">Regolamento per referendum</a>'
            b"</body></html>",
            text=(
                '<html><body><a href="/statuto">Statuto comunale vigente</a>'
                '<a href="/referendum">Regolamento per referendum</a></body></html>'
            ),
            headers={"Content-Type": "text/html"},
        ),
        statute_page: SimpleNamespace(
            status_code=200,
            url=statute_page,
            content=b"<html><body><div><h1>Statuto comunale</h1>"
            b'<a href="/files/statuto.p7m">Scarica PDF firmato</a>'
            b"</div></body></html>",
            text=(
                "<html><body><div><h1>Statuto comunale</h1>"
                '<a href="/files/statuto.p7m">Scarica PDF firmato</a>'
                "</div></body></html>"
            ),
            headers={"Content-Type": "text/html"},
        ),
        regulation_page: SimpleNamespace(
            status_code=200,
            url=regulation_page,
            content=b"<html><body><div><h1>Regolamento per referendum</h1>"
            b'<a href="/files/referendum.pdf">Scarica</a></div></body></html>',
            text=(
                "<html><body><div><h1>Regolamento per referendum</h1>"
                '<a href="/files/referendum.pdf">Scarica</a></div></body></html>'
            ),
            headers={"Content-Type": "text/html"},
        ),
        statute_p7m: SimpleNamespace(
            status_code=200,
            url=statute_p7m,
            content=b"%PDF-1.4",
            text="",
            headers={"Content-Type": "application/pkcs7-mime"},
        ),
        regulation_file: SimpleNamespace(
            status_code=200,
            url=regulation_file,
            content=b"%PDF-1.4",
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
        "scraper": _SCRAPER_SETTINGS,
    }

    documents = SiteNavigator(settings, client).find_documents(_community())

    assert {(item.tipo_documento, item.file_url) for item in documents} == {
        ("statuto", statute_p7m),
        ("regolamento", regulation_file),
    }


def test_navigator_follows_trusted_maggioli_and_javascript_download_links() -> None:
    home_url = "https://comune.example.it/"
    documents_url = "https://comune.example.it/it/documenti_pubblici/1000359"
    portal = "https://borgo.trasparenza-valutazione-merito.it"
    statute_section = f"{portal}/web/trasparenza/statuto"
    regulation_section = f"{portal}/web/trasparenza/regolamenti"
    statute_page = f"{portal}/web/trasparenza/dettaglio-statuto"
    regulation_page = f"{portal}/web/trasparenza/dettaglio-regolamento"
    statute_download = f"{portal}/web/trasparenza/download?uuid=statuto"
    regulation_download = f"{portal}/documents/download?uuid=regolamento"

    def html_response(url: str, html: str) -> SimpleNamespace:
        return SimpleNamespace(
            status_code=200,
            url=url,
            content=html.encode(),
            text=html,
            headers={"Content-Type": "text/html"},
        )

    responses = {
        home_url: html_response(
            home_url,
            '<a href="/it/documenti_pubblici/1000359">'
            "Statuto e Regolamenti</a>",
        ),
        documents_url: html_response(
            documents_url,
            f'<a href="{statute_section}">Statuto</a>'
            f'<a href="{regulation_section}">Regolamenti</a>'
            '<a href="https://eviltrasparenza-valutazione-merito.it/statuto">'
            "Statuto fraudolento</a>",
        ),
        statute_section: html_response(
            statute_section,
            f'<a href="{statute_page}">Statuto comunale vigente</a>',
        ),
        regulation_section: html_response(
            regulation_section,
            f'<a href="{regulation_page}">'
            "Regolamento per la partecipazione popolare</a>",
        ),
        statute_page: html_response(
            statute_page,
            "<h1>Statuto comunale vigente</h1>"
            '<button onclick="window.open(\'download?uuid=statuto\')">'
            "Scarica PDF</button>",
        ),
        regulation_page: html_response(
            regulation_page,
            "<h1>Regolamento per la partecipazione popolare</h1>"
            '<button onclick="window.open(\'/documents/download?uuid=regolamento\')">'
            "Scarica PDF</button>",
        ),
        statute_download: SimpleNamespace(
            status_code=200,
            url=statute_download,
            content=b"%PDF-statuto",
            text="",
            headers={"Content-Type": "application/pdf"},
        ),
        regulation_download: SimpleNamespace(
            status_code=200,
            url=regulation_download,
            content=b"%PDF-regolamento",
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
            "known_paths": [],
            "internal_search_queries": {},
        },
    }

    documents = SiteNavigator(settings, client).find_documents(_community())

    assert {(item.tipo_documento, item.file_url) for item in documents} == {
        ("statuto", statute_download),
        ("regolamento", regulation_download),
    }
    requested_urls = [call.args[0] for call in client.get.call_args_list]
    assert documents_url in requested_urls
    assert statute_page in requested_urls
    assert regulation_page in requested_urls
    assert (
        "https://eviltrasparenza-valutazione-merito.it/statuto"
        not in requested_urls
    )


def test_navigator_follows_maggioli_iframe_and_decodes_attachment_url() -> None:
    home_url = "https://comune.example.it/"
    documents_url = "https://comune.example.it/it/documenti_pubblici/1000359"
    portal = "https://borgo.trasparenza-valutazione-merito.it"
    statute_section = (
        f"{portal}/web/trasparenza/dettaglio-trasparenza?"
        "p_p_id=jcitygovmenutrasversaleleftcolumn_WAR_jcitygovalbiportlet&"
        "p_p_lifecycle=0&_jcitygovmenutrasversaleleftcolumn_WAR_"
        "jcitygovalbiportlet_current-page-parent=57720&"
        "_jcitygovmenutrasversaleleftcolumn_WAR_"
        "jcitygovalbiportlet_current-page=1452836406"
    )
    grid_url = f"{portal}/web/trasparenza/papca-g/-/papca/igrid/1452888464/1452836406"
    detail_url = (
        f"{portal}/web/trasparenza/papca-g/-/papca/display/"
        "9518913?p_p_state=pop_up"
    )
    download_url = (
        f"{portal}/web/trasparenza/papca-g?p_p_resource_id=downloadAllegato"
        "&id=23896451"
    )
    regulation_detail_url = (
        f"{portal}/web/trasparenza/papca-g/-/papca/display/"
        "9521874?p_p_state=pop_up"
    )
    regulation_search_result_url = (
        f"{portal}/web/trasparenza/dettaglio-trasparenza?"
        "_jcitygovmenutrasversaleleftcolumn_WAR_jcitygovalbiportlet_"
        "id_dettaglio_pubblicazione=9521874"
    )
    regulation_download_url = (
        f"{portal}/web/trasparenza/papca-g?p_p_resource_id=downloadAllegato"
        "&id=9521874"
    )
    encoded_download_url = base64.b64encode(download_url.encode()).decode()
    encoded_regulation_download_url = base64.b64encode(
        regulation_download_url.encode()
    ).decode()

    def html_response(url: str, html: str) -> SimpleNamespace:
        return SimpleNamespace(
            status_code=200,
            url=url,
            content=html.encode(),
            text=html,
            headers={"Content-Type": "text/html"},
        )

    grid_html = f"""
    <table><tbody>
      <tr>
        <td>ATTI GENERALI / STATUTI E LEGGI REGIONALI</td>
        <td>2015/65</td><td>STATUTO COMUNALE</td>
        <td><a href="{detail_url}" title="Apri Dettaglio"></a></td>
      </tr>
      <tr>
        <td>ATTI GENERALI / STATUTI E LEGGI REGIONALI</td>
        <td>0/0</td><td>CODICE ENTI LOCALI</td>
        <td><a href="{portal}/papca/display/9530009" title="Apri Dettaglio"></a></td>
      </tr>
    </tbody></table>
    """
    detail_html = f"""
    <h1>Dettaglio Atto</h1>
    <table><tbody><tr>
      <td>Titolo</td><td>Scarica Statuto Comunale Allegato parte integrante</td>
      <td><a href="javascript:void(0)" title="Download documento"
        onclick="window.open(atob('{encoded_download_url}'))"></a></td>
    </tr></tbody></table>
    """
    regulation_detail_html = f"""
    <h1>Dettaglio Atto</h1>
    <div>Categoria ATTI GENERALI</div>
    <table><tbody><tr>
      <td>Titolo</td>
      <td>Scarica Regolamento partecipazione e consultazione dei cittadini</td>
      <td><a href="javascript:void(0)" title="Download documento"
        onclick="window.open(atob('{encoded_regulation_download_url}'))"></a></td>
    </tr></tbody></table>
    """
    search_results = [
        {
            "link": regulation_search_result_url,
            "titoloDocumento": "Regolamento partecipazione e consultazione dei cittadini",
            "titoloTarget": "Atti amministrativi generali",
        }
    ]
    responses = {
        home_url: html_response(
            home_url,
            '<a href="/it/documenti_pubblici/1000359">'
            "Statuto e Regolamenti</a>",
        ),
        documents_url: html_response(
            documents_url,
            f'<a href="{html.escape(statute_section, quote=True)}">Statuto</a>',
        ),
        statute_section: html_response(
            statute_section,
            '<script>Liferay.authToken="test-auth";'
            'Liferay.ThemeDisplay={getCompanyId:function(){return"123"},'
            'getScopeGroupId:function(){return"456"}};</script>'
            '<a data-mainurl="/web/trasparenza/papca-g/-/papca/igrid/1452888464" '
            'data-idmenuitem="1452836406"></a>'
            f'<iframe src="{grid_url}" title="Statuto comunale"></iframe>',
        ),
        grid_url: html_response(
            grid_url,
            grid_html
            + f'<a href="{portal}/papca-g?format=pdf">Versione stampabile</a>',
        ),
        detail_url: html_response(detail_url, detail_html),
        regulation_detail_url: html_response(
            regulation_detail_url, regulation_detail_html
        ),
        download_url: SimpleNamespace(
            status_code=200,
            url=download_url,
            content=b"%PDF-statuto",
            text="",
            headers={"Content-Type": "application/pdf"},
        ),
        regulation_download_url: SimpleNamespace(
            status_code=200,
            url=regulation_download_url,
            content=b"%PDF-regolamento",
            text="",
            headers={"Content-Type": "application/pdf"},
        ),
    }
    client = Mock()
    client.get.side_effect = lambda url: responses.get(
        url,
        SimpleNamespace(status_code=404, url=url, content=b"", text="", headers={}),
    )
    client.post.return_value = SimpleNamespace(
        status_code=200,
        url=f"{portal}/api/jsonws/invoke",
        content=json.dumps(json.dumps(search_results)).encode(),
        text=json.dumps(json.dumps(search_results)),
        headers={"Content-Type": "application/json"},
    )
    settings = {
        "http": {"allowed_url_schemes": ["http", "https"]},
        "scraper": {
            **_SCRAPER_SETTINGS,
            "known_paths": [],
            "internal_search_queries": {"regolamento": ["partecipazione"]},
            "maggioli_search": {
                "host_suffix": "trasparenza-valutazione-merito.it",
                "endpoint_path": "/api/jsonws/invoke",
                "search_service": (
                    "/jcitygov-albi-portlet.ricercatrasversale/search-all"
                ),
                "result_limit": 10,
                "record_id_parameter_suffix": "_id_dettaglio_pubblicazione",
                "record_path_template": (
                    "/web/trasparenza/papca-g/-/papca/display/"
                    "{record_id}?p_p_state=pop_up"
                ),
            },
        },
    }

    documents = SiteNavigator(settings, client).find_documents(_community())

    assert {(item.tipo_documento, item.file_url) for item in documents} == {
        ("statuto", download_url),
        ("regolamento", regulation_download_url),
    }
    assert "statuto comunale" in documents[0].titolo_ufficiale.casefold()
    assert any(
        "regolamento partecipazione" in item.titolo_ufficiale.casefold()
        for item in documents
    )
    requested_urls = [call.args[0] for call in client.get.call_args_list]
    assert detail_url in requested_urls
    assert regulation_detail_url in requested_urls
    assert all(encoded_download_url not in url for url in requested_urls)
    assert all("format=pdf" not in url for url in requested_urls)
    assert f"{portal}/papca/display/9530009" not in requested_urls
    client.post.assert_called_once()


def test_maggioli_search_skips_other_trusted_portal_hosts(
    caplog: pytest.LogCaptureFixture,
) -> None:
    home_url = "https://comune.example.it/"
    portal_url = "https://servizi.example.it/portal.aspx"

    def response(url: str, html: str) -> SimpleNamespace:
        return SimpleNamespace(
            status_code=200,
            url=url,
            content=html.encode(),
            text=html,
            headers={"Content-Type": "text/html"},
        )

    client = Mock()
    client.get.side_effect = lambda url: {
        home_url: response(home_url, "<html></html>"),
        portal_url: response(portal_url, "<html>Portale servizi</html>"),
    }.get(url, SimpleNamespace(status_code=404, url=url, content=b"", text=""))
    settings = {
        "http": {"allowed_url_schemes": ["http", "https"]},
        "scraper": {
            **_SCRAPER_SETTINGS,
            "known_paths": [],
            "trusted_document_host_suffixes": [
                "servizi.example.it",
                "trasparenza-valutazione-merito.it",
            ],
            "additional_entrypoints": {
                "comunediprova": [{"url": portal_url, "context": "statuto"}]
            },
            "internal_search_queries": {
                "statuto": ["statuto comunale"],
                "regolamento": ["regolamento referendum"],
            },
            "maggioli_search": {
                "host_suffix": "trasparenza-valutazione-merito.it",
                "endpoint_path": "/api/jsonws/invoke",
                "search_service": "/jcitygov-albi-portlet/search-all",
                "result_limit": 10,
                "record_id_parameter_suffix": "_id_dettaglio_pubblicazione",
                "record_path_template": "/web/trasparenza/display/{record_id}",
            },
        },
    }

    with caplog.at_level(logging.WARNING):
        documents = SiteNavigator(settings, client).find_documents(_community())

    assert documents == []
    assert "Ricerca globale J-CityGov non disponibile" not in caplog.text
    client.post.assert_not_called()


def test_http_client_post_validates_url_and_uses_session() -> None:
    session = Mock(spec=requests.Session)
    response = Mock()
    session.post.return_value = response
    client = HttpClient(
        {
            "user_agent": "test-agent",
            "request_timeout_sec": 12,
            "delay_between_requests_sec": 0,
            "allowed_url_schemes": ["https"],
        },
        session=session,
    )

    assert client.post("https://example.com/api", {"cmd": "{}"}) is response
    session.post.assert_called_once_with(
        "https://example.com/api",
        data={"cmd": "{}"},
        headers={"User-Agent": "test-agent"},
        timeout=12.0,
        allow_redirects=True,
    )
    with pytest.raises(ScraperHTTPError, match="Schema o host"):
        client.post("http://example.com/api", {"cmd": "{}"})


def test_http_client_post_supports_multipart_form() -> None:
    session = Mock(spec=requests.Session)
    response = Mock()
    session.post.return_value = response
    client = HttpClient(
        {
            "user_agent": "test-agent",
            "request_timeout_sec": 12,
            "delay_between_requests_sec": 0,
            "allowed_url_schemes": ["https"],
        },
        session=session,
    )

    assert client.post(
        "https://example.com/search",
        {"query": "Statuto"},
        multipart=True,
    ) is response
    session.post.assert_called_once_with(
        "https://example.com/search",
        files=[("query", (None, "Statuto"))],
        headers={"User-Agent": "test-agent"},
        timeout=12.0,
        allow_redirects=True,
    )


@pytest.mark.parametrize(
    ("failure_mode", "expected_warning"),
    [
        ("rate_limit", "HTTP 429 durante la ricerca interna"),
        ("timeout", "Timeout durante la ricerca interna"),
    ],
)
def test_navigator_preserves_documents_when_internal_search_is_unavailable(
    caplog: pytest.LogCaptureFixture,
    failure_mode: str,
    expected_warning: str,
) -> None:
    home_url = "https://comune.example.it/"
    statute_search = (
        "https://comune.example.it/search?q=statuto+Comune+di+Prova"
    )
    regulation_search = (
        "https://comune.example.it/search?q=regolamento+referendum"
    )
    statute_page = "https://comune.example.it/documenti/statuto"
    home_html = (
        '<form action="/search" method="get">'
        '<input type="search" name="q"></form>'
    )
    search_html = '<a href="/documenti/statuto">Statuto comunale vigente</a>'
    statute_html = (
        '<h1>Statuto comunale vigente</h1>'
        '<a href="/files/statuto.pdf">Scarica PDF</a>'
    )
    responses = {
        home_url: SimpleNamespace(
            status_code=200,
            url=home_url,
            content=home_html.encode(),
            text=home_html,
            headers={"Content-Type": "text/html"},
        ),
        statute_search: SimpleNamespace(
            status_code=200,
            url=statute_search,
            content=search_html.encode(),
            text=search_html,
            headers={"Content-Type": "text/html"},
        ),
        regulation_search: SimpleNamespace(
            status_code=429,
            url=regulation_search,
            content=b"",
            text="",
            headers={"Content-Type": "text/html"},
        ),
        statute_page: SimpleNamespace(
            status_code=200,
            url=statute_page,
            content=statute_html.encode(),
            text=statute_html,
            headers={"Content-Type": "text/html"},
        ),
    }
    client = Mock()

    def get_response(url: str) -> SimpleNamespace:
        if url == regulation_search and failure_mode == "timeout":
            raise requests.Timeout("timeout test")
        return responses.get(
            url,
            SimpleNamespace(
                status_code=404, url=url, content=b"", text="", headers={}
            ),
        )

    client.get.side_effect = get_response
    settings = {
        "http": {"allowed_url_schemes": ["http", "https"]},
        "scraper": {
            **_SCRAPER_SETTINGS,
            "known_paths": [],
            "internal_search_queries": {
                "statuto": ["statuto {comune}"],
                "regolamento": ["regolamento referendum"],
            },
        },
    }

    with caplog.at_level(logging.WARNING):
        documents = SiteNavigator(settings, client).find_documents(_community())

    assert len(documents) == 1
    assert documents[0].tipo_documento == "statuto"
    assert documents[0].file_url == "https://comune.example.it/files/statuto.pdf"
    assert expected_warning in caplog.text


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
            "statuto comunale",
            "statuto+comunale",
            "Statuto Comunale",
            (
                "Amministrazione/Documenti-e-dati/"
                "Documenti-funzionamento-interno/Statuto-Comunale"
            ),
            "statuto-comunale.pdf",
        ),
        (
            "statuto",
            "statuto {comune}",
            "statuto+Comune+di+Prova",
            "Statuto comunale vigente",
            "documenti/statuto-comunale",
            "statuto-vigente.pdf",
        ),
        (
            "statuto",
            "statuto {comune}",
            "statuto+Comune+di+Prova",
            "Statuto comunale vigente",
            "documenti/statuto-comunale",
            "statuto-vigente.doc",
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


def test_navigator_uses_post_search_and_resolves_extensionless_attachment() -> None:
    home_url = "https://www.comune.example.it/it"
    entrypoint_url = (
        "https://servizi.example.it/cms/trasparenza/docs.aspx?R=1&CP=3"
    )
    results_url = (
        "https://servizi.example.it/cms/trasparenza/ricerca.aspx?CP=3"
    )
    detail_url = (
        "https://servizi.example.it/cms/trasparenza/dettaglio.aspx?CP=3&CDOC=677"
    )
    attachment_url = (
        "https://servizi.example.it/cms/trasparenza/getfile.aspx?ref=2616"
    )
    query_field = (
        "ctl00$ctl00$area_main$ContentPlaceHolderContenuto$"
        "trasparenza_container$btnSearch_hidden"
    )
    target_id = "ctl00_ctl00_area_main_ContentPlaceHolderContenuto_btnSearch_hidden"
    entrypoint_html = f"""
    <form method="post" action="./docs.aspx?R=1&amp;CP=3">
      <input type="hidden" name="__VIEWSTATE" value="view-state">
      <input type="search" placeholder="Cerca i documenti pubblicati">
      <input type="hidden" name="{query_field}" id="{target_id}" value="">
    </form>
    """
    results_html = (
        '<a href="/cms/trasparenza/dettaglio.aspx?CP=3&amp;CDOC=677">'
        "Statuto comunale</a>"
    )
    detail_html = (
        '<a href="/cms/trasparenza/getfile.aspx?ref=2616">'
        "Statuto del CC 31 2024</a>"
    )
    responses = {
        home_url: SimpleNamespace(
            status_code=500,
            url=home_url,
            content=b"",
            text="",
            headers={"Content-Type": "text/html"},
        ),
        entrypoint_url: SimpleNamespace(
            status_code=200,
            url=entrypoint_url,
            content=entrypoint_html.encode(),
            text=entrypoint_html,
            headers={"Content-Type": "text/html"},
        ),
        detail_url: SimpleNamespace(
            status_code=200,
            url=detail_url,
            content=detail_html.encode(),
            text=detail_html,
            headers={"Content-Type": "text/html"},
        ),
        attachment_url: SimpleNamespace(
            status_code=200,
            url=attachment_url,
            content=b"%PDF-1.4\n",
            text="",
            headers={"Content-Type": "application/unknown"},
        ),
    }
    client = Mock()
    client.get.side_effect = lambda url: responses.get(
        url,
        SimpleNamespace(status_code=404, url=url, content=b"", text="", headers={}),
    )
    client.post.return_value = SimpleNamespace(
        status_code=200,
        url=results_url,
        content=results_html.encode(),
        text=results_html,
        headers={"Content-Type": "text/html"},
    )
    community = Community(
        codice_istat="22001",
        comune="Lavis",
        comunita_di_valle="Valle di Prova",
        url_sito_ufficiale=home_url,
        slug="lavis",
    )
    settings = {
        "http": {"allowed_url_schemes": ["http", "https"]},
        "scraper": {
            **_SCRAPER_SETTINGS,
            "known_paths": [],
            "trusted_document_host_suffixes": ["servizi.example.it"],
            "additional_entrypoints": {
                "lavis": [{"url": entrypoint_url, "context": "statuto"}],
            },
            "internal_search_queries": {
                "statuto": ["statuto comunale"],
                "regolamento": [],
            },
        },
    }

    documents = SiteNavigator(settings, client).find_documents(community)

    assert len(documents) == 1
    assert documents[0].titolo_ufficiale == "Statuto del CC 31 2024"
    assert documents[0].pagina_scheda_url == detail_url
    assert documents[0].file_url == attachment_url
    client.post.assert_called_once_with(
        entrypoint_url,
        {
            "__VIEWSTATE": "view-state",
            query_field: "statuto comunale",
            "__EVENTTARGET": target_id,
            "__EVENTARGUMENT": '{"type":"search_start"}',
        },
        multipart=True,
    )


def test_process_community_classifies_missing_documents_as_institutional_errors(
    tmp_path: Path,
) -> None:
    navigator = Mock()
    navigator.find_documents.return_value = []
    navigator.technical_errors = []
    navigator.unverified_document_kinds = set()

    result = _process_community(
        _community(),
        navigator,
        Mock(),
        {"scraper": _SCRAPER_SETTINGS},
        tmp_path,
        dry_run=True,
        force=False,
    )

    assert "statuto" in result.institutional_errors
    assert result.institutional_errors["statuto"] == "Statuto comunale non trovato."
    assert "regolamento" in result.institutional_errors
    assert "grave" not in result.institutional_errors["regolamento"]
    assert not result.errors


def test_process_community_preserves_statute_when_regulation_page_returns_5xx(
    tmp_path: Path,
) -> None:
    community = _community()
    home_html = (
        '<html><body><a href="/files/statuto.pdf">Statuto comunale</a></body></html>'
    )
    home_response = SimpleNamespace(
        status_code=200,
        url=community.url_sito_ufficiale,
        content=home_html.encode(),
        text=home_html,
        headers={"Content-Type": "text/html"},
    )
    failed_response = SimpleNamespace(
        status_code=502,
        url="https://comune.example.it/Regolamenti",
        content=b"",
        text="",
        headers={},
    )
    client = Mock()
    client.get.side_effect = lambda url: (
        home_response
        if url == community.url_sito_ufficiale
        else failed_response
        if url == "https://comune.example.it/Regolamenti"
        else SimpleNamespace(
            status_code=404,
            url=url,
            content=b"",
            text="",
            headers={},
        )
    )
    settings = {
        "http": {"allowed_url_schemes": ["http", "https"]},
        "scraper": {
            **_SCRAPER_SETTINGS,
            "known_paths": [{"path": "/Regolamenti", "context": "regolamenti"}],
        },
    }
    navigator = SiteNavigator(settings, client)

    result = _process_community(
        community,
        navigator,
        client,
        settings,
        tmp_path,
        dry_run=True,
        force=False,
    )

    assert [document["tipo_documento"] for document in result.documents] == ["statuto"]
    assert any("HTTP 502" in error for error in result.errors)
    assert "regolamento" not in result.institutional_errors


def test_report_separates_error_categories_and_keeps_table_contiguous(
    tmp_path: Path,
) -> None:
    community = _community()
    statute = {
        "tipo_documento": "statuto",
        "titolo_ufficiale": "Statuto comunale",
        "data_ultima_modifica_pagina": "2024-04-15",
        "slug": community.slug,
        "nome_file": "Statuto.pdf",
        "validazione_pdfa": "non_verificabile",
        "anomalie": [
            "Anomalia PDF/A: veraPDF non disponibile: comando 'verapdf' non trovato nel PATH."
        ],
    }
    regulation = {
        "tipo_documento": "regolamento",
        "titolo_ufficiale": "Regolamento per i referendum",
        "slug": community.slug,
        "nome_file": "Regolamento_per_i_referendum.pdf",
        "testo_ricercabile": False,
        "anomalie": [
            (
                "Anomalia leggibilità: Il PDF non contiene testo estraibile; "
                "potrebbe essere una scansione senza OCR."
            )
        ],
    }
    found_result = CommunityResult(
        community,
        documents=[statute, regulation],
        anomalies=["Statuto reperito fuori dalla sezione prevista."],
    )
    missing_community = Community(
        codice_istat="22002",
        comune="Comune senza documenti",
        comunita_di_valle="Valle di Prova",
        url_sito_ufficiale="https://comune.example.it/",
        slug="comunesenzadocumenti",
    )
    missing_result = CommunityResult(
        missing_community,
        institutional_errors={
            "statuto": "Statuto comunale non trovato.",
            "regolamento": "Regolamento non reperibile.",
        },
    )
    technical_community = Community(
        codice_istat="22003",
        comune="Comune con errore tecnico",
        comunita_di_valle="Valle di Prova",
        url_sito_ufficiale="https://comune.example.it/",
        slug="comuneconerroretecnico",
    )
    technical_result = CommunityResult(
        technical_community,
        errors=["HTTP 500 durante la navigazione."],
    )
    results = [found_result, missing_result, technical_result]
    summary = build_summary(results)

    markdown = build_markdown_report(
        results,
        summary,
        tmp_path / "data" / "downloads",
        tmp_path / "data" / "reports",
    )

    assert "Comuni analizzati: **3**" in markdown
    assert "Statuti reperiti: **1**" in markdown
    assert "Regolamenti reperiti: **1**" in markdown
    assert "Errori tecnici in comuni: **1**" in markdown
    assert "Statuti non reperibili: **1**" in markdown
    assert "Regolamenti non reperibili: **1**" in markdown
    assert "Comune con errore tecnico: HTTP 500" in markdown
    assert "[✅ Statuto](../downloads/comunediprova/Statuto.pdf)" in markdown
    assert (
        "[✅ Regolamento per i referendum]"
        "(../downloads/comunediprova/Regolamento_per_i_referendum.pdf)"
    ) in markdown
    assert "2024-04-15" in markdown
    assert "veraPDF non disponibile" in markdown
    assert markdown.count("veraPDF non disponibile") == 1
    assert "potrebbe essere una scansione senza OCR" in markdown
    assert "non è necessariamente inesistente" in markdown
    assert "Comuni con anomalie/errori" not in markdown

    table_start = markdown.index("| --- |")
    table_end = markdown.index("\n\n## Errori tecnici", table_start)
    table = markdown[table_start:table_end]
    assert table.count("\n| ") == len(results)
    assert "Comune senza documenti" in table
    assert "❌ Non trovato" in table
    assert "❌ Non reperibile" in table
    assert "grave" not in markdown
    assert "gravissimo" not in markdown


def test_run_scraper_writes_downloads_summary_and_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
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

    def find_documents(
        self: SiteNavigator,
        community: Community,
    ) -> list[DocumentCandidate]:
        self.transparency_section_checked = True
        return candidates

    monkeypatch.setattr(
        "src.scraper.main.SiteNavigator.find_documents",
        find_documents,
    )
    monkeypatch.setattr(
        "src.scraper.main.SiteNavigator.document_found_in_transparency_section",
        lambda self, candidate: True,
    )
    monkeypatch.setattr(
        "src.scraper.main.SiteNavigator.get_page_html",
        lambda self, url: "<p>Ultimo aggiornamento: 15/04/2024</p>",
    )
    monkeypatch.setattr("src.scraper.pdf_utils.shutil.which", lambda _: None)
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
    assert statute_metadata["validazione_pdfa"] == "non_verificabile"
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
    assert (
        "Statuto comunale reperito fuori dalla sezione Amministrazione Trasparente"
        not in caplog.text
    )
    error_log = (reports_dir / "scraper_error.log").read_text(encoding="utf-8")
    assert (
        "Statuto comunale reperito fuori dalla sezione Amministrazione Trasparente"
        not in error_log
    )
    assert "Anomalia PDF/A" in error_log


def test_run_scraper_logs_and_preserves_non_pdf_document(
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
        "https://comune.example.it/files/statuto.doc",
    )
    monkeypatch.setattr(
        "src.scraper.main.SiteNavigator.find_documents",
        lambda self, community: [candidate],
    )
    monkeypatch.setattr(
        "src.scraper.main.SiteNavigator.get_page_html",
        lambda self, url: "<p>Statuto comunale</p>",
    )
    session = Mock(spec=requests.Session)
    session.get.return_value = SimpleNamespace(
        status_code=200,
        url=candidate.file_url,
        content=b"original Word file",
        headers={"Content-Type": "application/msword"},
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

    with caplog.at_level(logging.WARNING):
        result = run_scraper(
            settings,
            continue_after_error=True,
            session=session,
        )

    output_dir = tmp_path / "data" / "downloads" / "comunediprova"
    assert result == 0
    assert (output_dir / "Statuto.doc").read_bytes() == b"original Word file"
    metadata = json.loads(
        (output_dir / "Statuto.meta.json").read_text(encoding="utf-8")
    )
    assert metadata["validazione_pdfa"] == "non_applicabile"
    assert "Anomalia formato" in caplog.text
    assert "non PDF" in caplog.text
    error_log = (
        tmp_path / "data" / "reports" / "scraper_error.log"
    ).read_text(encoding="utf-8")
    assert "Anomalia formato" in error_log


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

    def find_documents(
        self: SiteNavigator,
        community: Community,
    ) -> list[DocumentCandidate]:
        self.transparency_section_checked = True
        return candidates

    monkeypatch.setattr(
        "src.scraper.main.SiteNavigator.find_documents",
        find_documents,
    )
    monkeypatch.setattr(
        "src.scraper.main.SiteNavigator.document_found_in_transparency_section",
        lambda self, candidate: True,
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

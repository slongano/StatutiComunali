"""Test unitari del modulo di ricerca degli URL comunali."""

import csv
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from src.url_finder.csv_file import CSVStructureError, read_communities
from src.url_finder.main import URLFinder, URLResolutionError, run_url_finder
from src.url_finder.slug import candidate_urls, normalize_slug
from src.url_finder.validation import URLValidationError, validate_url

_DOMAIN_TEMPLATES = {
    "capital": "https://comune.{slug}.it",
    "trentino": "https://www.comune.{slug}.tn.it",
    "south_tyrol_italian": "https://www.comune.{slug}.bz.it",
    "south_tyrol_german": "https://www.gemeinde.{slug}.bz.it",
    "historical": "https://www.comune{slug}.it",
}


def _settings(csv_path: Path, reports_path: Path) -> dict[str, object]:
    return {
        "paths": {
            "comuni_list": str(csv_path),
            "reports_dir": str(reports_path),
        },
        "url_finder": {
            "partial_max_age_hours": 24,
            "error_log_filename": "url_finder_error.log",
            "search_max_results": 10,
            "preferred_search_domain_suffixes": [".tn.it", ".bz.it", ".it"],
            "domains": _DOMAIN_TEMPLATES,
            "strict_municipality_names": ["Pieve di Bono-Prezzo"],
        },
        "http": {
            "request_timeout_sec": 1,
            "user_agent": "test-agent",
            "delay_between_requests_sec": 0,
            "allowed_url_schemes": ["http", "https"],
        },
    }


def test_normalize_slug_removes_accents_spaces_apostrophes_and_hyphens() -> None:
    assert normalize_slug("Sant'Orsola Terme") == "santorsolaterme"
    assert normalize_slug("Campitello di Fassa-Ciampedel") == "campitellodifassaciampedel"
    assert normalize_slug("Vlarötz") == "vlarotz"


def test_candidate_urls_keep_expected_order_and_capital_exception() -> None:
    assert candidate_urls("Fierozzo-Vlarötz", _DOMAIN_TEMPLATES) == [
        "https://www.comune.fierozzovlarotz.tn.it",
        "https://www.comune.fierozzo.tn.it",
        "https://www.comune.fierozzo-vlarotz.tn.it",
        "https://www.comune.fierozzovlarotz.bz.it",
        "https://www.gemeinde.vlarotz.bz.it",
        "https://www.comunefierozzovlarotz.it",
    ]
    assert candidate_urls("Trento", _DOMAIN_TEMPLATES) == ["https://comune.trento.it"]


def test_hyphenated_name_tries_full_slug_before_shortened_tn_slug() -> None:
    candidates = candidate_urls("Vignola-Falesina", _DOMAIN_TEMPLATES)

    assert candidates[:2] == [
        "https://www.comune.vignolafalesina.tn.it",
        "https://www.comune.vignola.tn.it",
    ]
    assert candidates[-1] == "https://www.comunevignolafalesina.it"


@pytest.mark.parametrize(
    ("name", "expected_slugs"),
    [
        (
            "Pergine Valsugana",
            ["perginevalsugana", "pergine-valsugana", "pergine", "valsugana"],
        ),
        (
            "Ronchi Valsugana",
            ["ronchivalsugana", "ronchi-valsugana", "ronchi", "valsugana"],
        ),
        (
            "Castello-Molina di Fiemme",
            [
                "castellomolinadifiemme",
                "castello",
                "castello-molinadifiemme",
                "castello-molina-di-fiemme",
                "castellomolinadi",
                "castellomolina",
            ],
        ),
        (
            "Castello Tesino",
            ["castellotesino", "castello-tesino", "castello", "tesino"],
        ),
        (
            "Altopiano della Vigolana",
            [
                "altopianodellavigolana",
                "altopiano-della-vigolana",
                "altopianodella",
                "altopiano",
                "vigolana",
            ],
        ),
    ],
)
def test_multiword_names_retry_shorter_slugs_in_order(
    name: str, expected_slugs: list[str]
) -> None:
    candidates = candidate_urls(name, _DOMAIN_TEMPLATES)

    assert candidates[: len(expected_slugs)] == [
        f"https://www.comune.{slug}.tn.it" for slug in expected_slugs
    ]


def test_compound_name_uses_full_slug_as_primary_candidate() -> None:
    candidates = candidate_urls("Castello-Molina di Fiemme", _DOMAIN_TEMPLATES)

    assert candidates[0] == "https://www.comune.castellomolinadifiemme.tn.it"


@pytest.mark.parametrize(
    ("municipality", "attempted_slugs", "page_name"),
    [
        ("Vignola-Falesina", ["vignolafalesina", "vignola"], "Vignola"),
        (
            "Pergine Valsugana",
            ["perginevalsugana", "pergine-valsugana", "pergine"],
            "Pergine Valsugana",
        ),
    ],
)
def test_url_finder_retries_shortened_slug_after_full_candidate_fails(
    tmp_path: Path,
    municipality: str,
    attempted_slugs: list[str],
    page_name: str,
) -> None:
    session = Mock(spec=requests.Session)
    session.get.side_effect = [
        *[
            Mock(status_code=404, url=f"https://{slug}.example.it", text="")
            for slug in attempted_slugs[:-1]
        ],
        Mock(
            status_code=200,
            url=f"https://{attempted_slugs[-1]}.example.it",
            text=f"Comune di {page_name} - Amministrazione Trasparente",
        ),
    ]
    finder = URLFinder(
        _settings(tmp_path / "comuni.csv", tmp_path / "reports"),
        session,
    )

    result = finder.resolve(municipality)

    requested_urls = [call.args[0] for call in session.get.call_args_list]
    assert requested_urls == [
        f"https://www.comune.{slug}.tn.it" for slug in attempted_slugs
    ]
    assert result == f"https://{attempted_slugs[-1]}.example.it"


def test_url_finder_replaces_invalid_existing_pieve_url_with_hyphenated_domain(
    tmp_path: Path,
) -> None:
    invalid_url = "https://www.comune.pievedibono.tn.it/"
    expected_url = "https://www.comune.pievedibono-prezzo.tn.it"
    session = Mock(spec=requests.Session)

    def get_response(url: str, **kwargs: object) -> Mock:
        if url == expected_url:
            return Mock(
                status_code=200,
                url=expected_url,
                text=(
                    "<html><title>Comune di Pieve di Bono-Prezzo</title>"
                    "<body>Amministrazione Trasparente</body></html>"
                ),
            )
        if url in {invalid_url, "https://www.comune.pievedibono.tn.it"}:
            return Mock(
                status_code=200,
                url=url,
                text=(
                    "<html><title>Comune di Pieve di Bono</title>"
                    "<body>Amministrazione Trasparente</body></html>"
                ),
            )
        return Mock(status_code=404, url=url, text="")

    session.get.side_effect = get_response
    finder = URLFinder(
        _settings(tmp_path / "comuni.csv", tmp_path / "reports"),
        session,
    )

    result = finder.resolve("Pieve di Bono-Prezzo", invalid_url)

    requested_urls = [call.args[0] for call in session.get.call_args_list]
    assert requested_urls[:4] == [
        invalid_url,
        "https://www.comune.pievedibonoprezzo.tn.it",
        "https://www.comune.pievedibono.tn.it",
        expected_url,
    ]
    assert result == expected_url


def test_read_communities_reports_missing_required_columns(tmp_path: Path) -> None:
    csv_path = tmp_path / "comuni.csv"
    csv_path.write_text("codice_istat,comune\n1,Comune\n", encoding="utf-8")

    with pytest.raises(CSVStructureError, match="comunita_di_valle"):
        read_communities(csv_path)


def test_read_communities_adds_url_column_and_checks_required_values(
    tmp_path: Path,
) -> None:
    csv_path = tmp_path / "comuni.csv"
    csv_path.write_text(
        "codice_istat,comune,comunita_di_valle\n1,Comune,\n",
        encoding="utf-8",
    )

    with pytest.raises(CSVStructureError, match=r"Riga 2, comune Comune"):
        read_communities(csv_path)

    csv_path.write_text(
        "codice_istat,comune,comunita_di_valle\n1,Comune,Valle\n",
        encoding="utf-8",
    )
    rows, columns = read_communities(csv_path)
    assert columns[-1] == "url_sito_ufficiale"
    assert rows[0]["url_sito_ufficiale"] == ""


def test_validate_url_accepts_relevant_page_and_returns_final_url() -> None:
    session = Mock(spec=requests.Session)
    session.get.return_value = Mock(
        status_code=200,
        url="https://www.comune.example.it/",
        text=(
            "<html><title>Comune di Predazzo</title>"
            "<body>Amministrazione Trasparente</body></html>"
        ),
    )

    result = validate_url(
        "http://example.it",
        "Predazzo",
        session,
        timeout=5,
        user_agent="test-agent",
        allowed_schemes=["http", "https"],
    )

    assert result == "https://www.comune.example.it/"
    session.get.assert_called_once_with(
        "http://example.it",
        headers={"User-Agent": "test-agent"},
        timeout=5,
        allow_redirects=True,
    )


def test_validate_url_rejects_non_200_and_irrelevant_html() -> None:
    session = Mock(spec=requests.Session)
    session.get.return_value = Mock(
        status_code=200,
        url="https://example.it/",
        text="<html><body>Comune di un altro paese</body></html>",
    )
    with pytest.raises(URLValidationError, match="non contiene"):
        validate_url(
            "https://example.it", "Predazzo", session, 5, "test-agent", ["http", "https"]
        )

    session.get.return_value.status_code = 404
    with pytest.raises(URLValidationError, match="HTTP 404"):
        validate_url(
            "https://example.it", "Predazzo", session, 5, "test-agent", ["http", "https"]
        )


def test_validate_url_can_require_full_compound_municipality_name() -> None:
    session = Mock(spec=requests.Session)
    session.get.return_value = Mock(
        status_code=200,
        url="https://www.comune.pievedibono.tn.it/",
        text=(
            "<html><title>Comune di Pieve di Bono</title>"
            "<body>Amministrazione Trasparente. Il Comune di Pieve di Bono "
            "si è fuso nel Comune di Pieve di Bono-Prezzo.</body></html>"
        ),
    )

    with pytest.raises(URLValidationError, match="non contiene"):
        validate_url(
            "https://www.comune.pievedibono.tn.it/",
            "Pieve di Bono-Prezzo",
            session,
            timeout=5,
            user_agent="test-agent",
            allowed_schemes=["http", "https"],
            require_full_name=True,
        )

    session.get.return_value.text = (
        "<html><title>Comune di Pieve di Bono-Prezzo</title>"
        "<body>Amministrazione Trasparente</body></html>"
    )
    session.get.return_value.url = "https://www.comune.pievedibono-prezzo.tn.it/"
    assert validate_url(
        "https://www.comune.pievedibono-prezzo.tn.it/",
        "Pieve di Bono-Prezzo",
        session,
        timeout=5,
        user_agent="test-agent",
        allowed_schemes=["http", "https"],
        require_full_name=True,
    ) == "https://www.comune.pievedibono-prezzo.tn.it/"


def test_validate_url_rejects_malformed_url_without_request() -> None:
    session = Mock(spec=requests.Session)

    with pytest.raises(URLValidationError, match="URL non valido"):
        validate_url("http://[", "Predazzo", session, 5, "test-agent", ["http", "https"])

    session.get.assert_not_called()


def test_read_communities_keeps_extra_columns(tmp_path: Path) -> None:
    csv_path = tmp_path / "comuni.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(["codice_istat", "comune", "comunita_di_valle", "note"])
        writer.writerow(["1", "Comune", "Valle", "nota"])

    rows, columns = read_communities(csv_path)
    assert rows[0]["note"] == "nota"
    assert "url_sito_ufficiale" in columns


def test_dry_run_does_not_change_csv_or_create_checkpoint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv_path = tmp_path / "comuni.csv"
    original = "codice_istat,comune,comunita_di_valle\n1,Comune,Valle\n"
    csv_path.write_text(original, encoding="utf-8")
    monkeypatch.setattr(
        URLFinder,
        "resolve",
        lambda self, municipality, existing_url="": "https://comune.example.it",
    )

    result = run_url_finder(
        _settings(csv_path, tmp_path / "reports"),
        dry_run=True,
        session=Mock(spec=requests.Session),
    )

    assert result == 0
    assert csv_path.read_text(encoding="utf-8") == original
    assert not Path(f"{csv_path}.partial").exists()
    assert not (tmp_path / "reports").exists()


def test_recent_partial_resumes_after_last_completed_community(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv_path = tmp_path / "comuni.csv"
    csv_path.write_text(
        "codice_istat,comune,comunita_di_valle\n"
        "1,Primo,Valle\n"
        "2,Secondo,Valle\n",
        encoding="utf-8",
    )
    first_run: list[str] = []

    def fail_on_second(
        self: URLFinder, municipality: str, existing_url: str = ""
    ) -> str:
        first_run.append(municipality)
        if municipality == "Secondo":
            raise URLResolutionError(municipality, ["https://example.it"], "HTTP 404")
        return "https://primo.example.it"

    monkeypatch.setattr(URLFinder, "resolve", fail_on_second)
    session = Mock(spec=requests.Session)
    settings = _settings(csv_path, tmp_path / "reports")

    assert run_url_finder(settings, session=session) == 1
    assert first_run == ["Primo", "Secondo"]
    assert Path(f"{csv_path}.partial").exists()

    resumed: list[str] = []

    def resolve_remaining(
        self: URLFinder, municipality: str, existing_url: str = ""
    ) -> str:
        resumed.append(municipality)
        return "https://secondo.example.it"

    monkeypatch.setattr(URLFinder, "resolve", resolve_remaining)
    assert run_url_finder(settings, session=session) == 0

    assert resumed == ["Secondo"]
    assert not Path(f"{csv_path}.partial").exists()
    rows, _ = read_communities(csv_path)
    assert [row["url_sito_ufficiale"] for row in rows] == [
        "https://primo.example.it",
        "https://secondo.example.it",
    ]


def test_continue_after_error_logs_and_processes_later_communities(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    csv_path = tmp_path / "comuni.csv"
    csv_path.write_text(
        "codice_istat,comune,comunita_di_valle\n"
        "1,Primo,Valle\n"
        "2,Secondo,Valle\n",
        encoding="utf-8",
    )
    processed: list[str] = []

    def fail_on_first(
        self: URLFinder, municipality: str, existing_url: str = ""
    ) -> str:
        processed.append(municipality)
        if municipality == "Primo":
            raise URLResolutionError(
                municipality,
                ["https://comune.primo.tn.it"],
                "HTTP 404",
            )
        return "https://secondo.example.it"

    monkeypatch.setattr(URLFinder, "resolve", fail_on_first)
    reports_path = tmp_path / "reports"

    result = run_url_finder(
        _settings(csv_path, reports_path),
        continue_after_error=True,
        session=Mock(spec=requests.Session),
    )

    assert result == 0
    assert processed == ["Primo", "Secondo"]
    error_log = reports_path / "url_finder_error.log"
    assert error_log.exists()
    assert '"codice_istat": "1"' in error_log.read_text(encoding="utf-8")
    rows, _ = read_communities(csv_path)
    assert rows[0]["url_sito_ufficiale"] == ""
    assert rows[1]["url_sito_ufficiale"] == "https://secondo.example.it"

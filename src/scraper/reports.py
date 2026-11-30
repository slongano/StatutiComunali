"""Creazione del riepilogo JSON e del report Markdown."""

import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from src.scraper.models import CommunityResult
from src.scraper.storage import write_bytes_atomically, write_json_atomically


def build_summary(results: list[CommunityResult]) -> dict[str, Any]:
    """Crea un riepilogo aggregato per l'esecuzione completata."""
    statute_count = sum(
        document["tipo_documento"] == "statuto"
        for result in results
        for document in result.documents
    )
    regulation_count = sum(
        document["tipo_documento"] == "regolamento"
        for result in results
        for document in result.documents
    )
    anomaly_communities = sum(
        bool(
            result.errors
            or result.anomalies
            or any(document.get("anomalia") for document in result.documents)
        )
        for result in results
    )
    return {
        "data_generazione": datetime.now(UTC).isoformat(),
        "comuni_analizzati": len(results),
        "statuti_trovati": statute_count,
        "regolamenti_referendum_trovati": regulation_count,
        "comuni_con_anomalie": anomaly_communities,
        "comuni": [
            {
                "codice_istat": result.community.codice_istat,
                "comune": result.community.comune,
                "comunita_di_valle": result.community.comunita_di_valle,
                "slug": result.community.slug,
                "documenti": result.documents,
                "errori": result.errors,
                "anomalie": result.anomalies,
            }
            for result in results
        ],
    }


def build_markdown_report(
    results: list[CommunityResult],
    summary: dict[str, Any],
    downloads_dir: Path,
    reports_dir: Path,
) -> str:
    """Genera statistiche e tabella Markdown leggibile da una persona."""
    lines = [
        "# Report ricerca statuti e regolamenti",
        "",
        f"Generato: {summary['data_generazione']}",
        "",
        "## Riepilogo statistico",
        "",
        f"- Comuni analizzati: **{summary['comuni_analizzati']}**",
        f"- Statuti trovati: **{summary['statuti_trovati']}**",
        (
            "- Regolamenti referendum e partecipazione trovati: "
            f"**{summary['regolamenti_referendum_trovati']}**"
        ),
        f"- Comuni con anomalie/errori: **{summary['comuni_con_anomalie']}**",
        "",
        "## Esito per comune",
        "",
        "| Comunità di Valle | Comune | Statuto | Regolamento Referendum |",
        "| --- | --- | --- | --- |",
    ]
    for result in results:
        statute = next(
            (
                document
                for document in result.documents
                if document["tipo_documento"] == "statuto"
            ),
            None,
        )
        regulations = [
            document
            for document in result.documents
            if document["tipo_documento"] == "regolamento"
        ]
        statute_cell = (
            _document_link(statute, downloads_dir, reports_dir, "✅ Statuto")
            if statute
            else "❌"
        )
        if statute and statute.get("data_ultima_modifica_pagina"):
            statute_cell += f" (modifica: {_escape_cell(str(statute['data_ultima_modifica_pagina']))})"
        regulation_cell = (
            "<br>".join(
                _document_link(
                    document,
                    downloads_dir,
                    reports_dir,
                    "✅ " + _escape_cell(str(document["titolo_ufficiale"])),
                )
                for document in regulations
            )
            if regulations
            else "❌"
        )
        lines.append(
            "| "
            + " | ".join(
                (
                    _escape_cell(result.community.comunita_di_valle),
                    _escape_cell(result.community.comune),
                    statute_cell,
                    regulation_cell,
                )
            )
            + " |"
        )

        details = [*result.errors, *result.anomalies]
        details.extend(
            str(document["anomalia"])
            for document in result.documents
            if document.get("anomalia")
        )
        if details:
            lines.append("")
            lines.append(
                f"**Anomalie {_escape_cell(result.community.comune)}:** "
                + "; ".join(_escape_cell(detail) for detail in details)
            )
    return "\n".join(lines) + "\n"


def write_reports(
    results: list[CommunityResult],
    reports_dir: Path,
    downloads_dir: Path,
    scraper_settings: Mapping[str, Any],
) -> dict[str, Any]:
    """Scrive entrambi i report usando file temporanei atomici."""
    summary = build_summary(results)
    report = build_markdown_report(results, summary, downloads_dir, reports_dir)
    partial_suffix = str(scraper_settings["partial_suffix"])
    write_json_atomically(
        reports_dir / str(scraper_settings["summary_filename"]),
        summary,
        partial_suffix,
    )
    write_bytes_atomically(
        reports_dir / str(scraper_settings["report_filename"]),
        report.encode("utf-8"),
        partial_suffix,
    )
    return summary


def _document_link(
    document: dict[str, Any],
    downloads_dir: Path,
    reports_dir: Path,
    label: str,
) -> str:
    """Crea un collegamento relativo al file scaricato."""
    local_path = downloads_dir / str(document["slug"]) / str(document["nome_file"])
    relative_path = Path(os.path.relpath(local_path, reports_dir)).as_posix()
    link = quote(relative_path, safe="/._-")
    return f"[{label}]({link})"


def _escape_cell(value: str) -> str:
    """Evita che dati del portale alterino la struttura della tabella."""
    return value.replace("|", r"\|").replace("\n", " ").strip()

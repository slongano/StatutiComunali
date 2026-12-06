"""Creazione del riepilogo JSON e del report Markdown."""

import os
from collections import Counter
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from src.scraper.models import CommunityResult
from src.scraper.storage import write_bytes_atomically, write_json_atomically


def build_summary(results: list[CommunityResult]) -> dict[str, Any]:
    """Crea un riepilogo aggregato con errori e anomalie separati."""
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
    document_anomaly_count = sum(
        bool(_document_anomalies(document))
        for result in results
        for document in result.documents
    ) + sum(
        sum(len(messages) for messages in result.document_errors.values())
        for result in results
    )
    pdfa_unverified_count = sum(
        document.get("validazione_pdfa") == "non_verificabile"
        for result in results
        for document in result.documents
    )
    return {
        "data_generazione": datetime.now(UTC).isoformat(),
        "comuni_analizzati": len(results),
        "statuti_trovati": statute_count,
        "regolamenti_referendum_trovati": regulation_count,
        "statuti_non_reperibili": sum(
            "statuto" in result.institutional_errors for result in results
        ),
        "regolamenti_non_reperibili": sum(
            "regolamento" in result.institutional_errors for result in results
        ),
        "comuni_con_errori_tecnici": sum(bool(result.errors) for result in results),
        "comuni_con_errori_istituzionali": sum(
            bool(result.institutional_errors) for result in results
        ),
        "comuni_con_anomalie_reperibilita": sum(
            bool(result.anomalies) for result in results
        ),
        "documenti_con_anomalie": document_anomaly_count,
        "pdfa_non_verificabile": pdfa_unverified_count,
        "problemi_tecnici_pdfa": _pdfa_technical_issues(results),
        "comuni": [
            {
                "codice_istat": result.community.codice_istat,
                "comune": result.community.comune,
                "comunita_di_valle": result.community.comunita_di_valle,
                "slug": result.community.slug,
                "documenti": result.documents,
                "errori_tecnici": result.errors,
                "errori_istituzionali": result.institutional_errors,
                "errori_documentali": result.document_errors,
                "anomalie_reperibilita_pubblicazione": result.anomalies,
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
    """Genera un report Markdown con tabella continua e categorie distinte."""
    lines = [
        "# Report ricerca statuti e regolamenti",
        "",
        f"Generato: {summary['data_generazione']}",
        "",
        "## Riepilogo",
        "",
        f"- Comuni analizzati: **{summary['comuni_analizzati']}**",
        f"- Statuti reperiti: **{summary['statuti_trovati']}**",
        f"- Regolamenti reperiti: **{summary['regolamenti_referendum_trovati']}**",
        f"- Errori tecnici in comuni: **{summary['comuni_con_errori_tecnici']}**",
        (
            "- Errori istituzionali in comuni: "
            f"**{summary['comuni_con_errori_istituzionali']}**"
        ),
        (
            "- Statuti non reperibili: "
            f"**{summary['statuti_non_reperibili']}**"
        ),
        (
            "- Regolamenti non reperibili: "
            f"**{summary['regolamenti_non_reperibili']}**"
        ),
        (
            "- Comuni con anomalie di reperibilità/pubblicazione: "
            f"**{summary['comuni_con_anomalie_reperibilita']}**"
        ),
        f"- Segnalazioni documentali: **{summary['documenti_con_anomalie']}**",
        f"- PDF/A non verificabili: **{summary['pdfa_non_verificabile']}**",
        "",
        (
            "Un documento non reperito non è necessariamente inesistente: "
            "il dato segnala che non è stato trovato con le ricerche eseguite "
            "sul sito istituzionale."
        ),
        "",
        "## Esito per comune",
        "",
        "| Comunità di Valle | Comune | Statuto | Regolamento referendum/partecipazione |",
        "| --- | --- | --- | --- |",
    ]
    for result in results:
        statute = _find_document(result, "statuto")
        regulations = [
            document
            for document in result.documents
            if document["tipo_documento"] == "regolamento"
        ]
        statute_cell = (
            _document_link(statute, downloads_dir, reports_dir, "✅ Statuto")
            if statute
            else _missing_document_cell(result, "statuto")
        )
        if statute and statute.get("data_ultima_modifica_pagina"):
            statute_cell += (
                " (modifica: "
                f"{_escape_cell(str(statute['data_ultima_modifica_pagina']))})"
            )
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
            else _missing_document_cell(result, "regolamento")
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

    _append_section(
        lines,
        "## Errori tecnici",
        [
            (
                f"veraPDF: {issue['messaggio']} "
                f"(validazione non eseguita per {issue['documenti']} documenti)."
            )
            for issue in summary["problemi_tecnici_pdfa"]
        ]
        + [
            f"{result.community.comune}: {message}"
            for result in results
            for message in result.errors
        ],
    )
    _append_section(
        lines,
        "## Errori istituzionali",
        [
            f"{result.community.comune}: {message}"
            for result in results
            for message in result.institutional_errors.values()
        ],
    )
    _append_section(
        lines,
        "## Anomalie di reperibilità e pubblicazione",
        [
            f"{result.community.comune}: {message}"
            for result in results
            for message in result.anomalies
        ],
    )

    document_details = [
        f"{result.community.comune} — {document['titolo_ufficiale']}: {message}"
        for result in results
        for document in result.documents
        for message in _document_anomalies(document)
    ]
    document_details.extend(
        f"{result.community.comune} — {kind}: {message}"
        for result in results
        for kind, messages in result.document_errors.items()
        for message in messages
    )
    _append_section(lines, "## Anomalie documentali e di formato", document_details)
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


def _find_document(
    result: CommunityResult,
    kind: str,
) -> dict[str, Any] | None:
    """Trova il documento individuato di un tipo."""
    return next(
        (
            document
            for document in result.documents
            if document["tipo_documento"] == kind
        ),
        None,
    )


def _missing_document_cell(result: CommunityResult, kind: str) -> str:
    """Descrive in tabella l'assenza o il mancato processamento del documento."""
    institutional_error = result.institutional_errors.get(kind)
    if institutional_error:
        if kind == "statuto":
            return "❌ Non trovato"
        return "❌ Non reperibile"
    if result.document_errors.get(kind):
        return "⚠️ File non leggibile"
    if result.errors:
        return "⚠️ Esito non verificato (errore tecnico)"
    return "—"


def _document_anomalies(document: Mapping[str, Any]) -> list[str]:
    """Restituisce le anomalie documentali, senza duplicare errori globali veraPDF."""
    raw_anomalies = document.get("anomalie", [])
    if isinstance(raw_anomalies, str):
        anomalies = [raw_anomalies]
    elif isinstance(raw_anomalies, list):
        anomalies = [str(anomaly) for anomaly in raw_anomalies]
    else:
        anomalies = []
    singular_anomaly = document.get("anomalia")
    if isinstance(singular_anomaly, str) and singular_anomaly not in anomalies:
        anomalies.append(singular_anomaly)

    if document.get("validazione_pdfa") == "non_verificabile":
        anomalies = [anomaly for anomaly in anomalies if "Anomalia PDF/A:" not in anomaly]
    return anomalies


def _pdfa_technical_issues(
    results: list[CommunityResult],
) -> list[dict[str, Any]]:
    """Raggruppa gli esiti PDF/A non verificabili per causa."""
    issue_counts: Counter[str] = Counter()
    for result in results:
        for document in result.documents:
            if document.get("validazione_pdfa") != "non_verificabile":
                continue
            raw_anomaly = document.get("anomalia_pdfa")
            if not isinstance(raw_anomaly, str):
                raw_anomalies = document.get("anomalie", [])
                if isinstance(raw_anomalies, list):
                    raw_anomaly = next(
                        (
                            anomaly.split("Anomalia PDF/A:", maxsplit=1)[-1].strip()
                            for anomaly in raw_anomalies
                            if "Anomalia PDF/A:" in str(anomaly)
                        ),
                        None,
                    )
            message = (
                raw_anomaly
                if isinstance(raw_anomaly, str) and raw_anomaly
                else "Esito di conformità non disponibile."
            )
            issue_counts[message.removeprefix("Anomalia PDF/A: ").strip()] += 1
    return [
        {"messaggio": message, "documenti": count}
        for message, count in sorted(issue_counts.items())
    ]


def _append_section(lines: list[str], title: str, items: list[str]) -> None:
    """Aggiunge una sezione di dettagli senza interrompere la tabella principale."""
    lines.extend(["", title, ""])
    if items:
        lines.extend(f"- {item}" for item in items)
    else:
        lines.append("- Nessuno.")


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

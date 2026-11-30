"""Lettura e salvataggio atomico del CSV dei comuni."""

import csv
import os
import tempfile
from pathlib import Path

REQUIRED_COLUMNS = ("codice_istat", "comune", "comunita_di_valle")
URL_COLUMN = "url_sito_ufficiale"
CHECKPOINT_COLUMN = "_url_finder_completed"


class CSVStructureError(ValueError):
    """Errore strutturale nel CSV dei comuni."""


def read_communities(path: Path) -> tuple[list[dict[str, str]], list[str]]:
    """Legge il CSV e verifica intestazione e campi obbligatori."""
    with path.open(encoding="utf-8-sig", newline="") as csv_file:
        reader = csv.DictReader(csv_file)
        fieldnames = reader.fieldnames or []
        missing_columns = [column for column in REQUIRED_COLUMNS if column not in fieldnames]
        if missing_columns:
            missing = ", ".join(missing_columns)
            raise CSVStructureError(f"Colonne obbligatorie mancanti: {missing}")

        rows: list[dict[str, str]] = []
        for line_number, raw_row in enumerate(reader, start=2):
            row = {
                key: value or ""
                for key, value in raw_row.items()
                if key is not None
            }
            municipality = row.get("comune", "").strip() or "(nome non disponibile)"
            for column in REQUIRED_COLUMNS:
                if not row.get(column, "").strip():
                    raise CSVStructureError(
                        f"Riga {line_number}, comune {municipality}: "
                        f"campo obbligatorio '{column}' vuoto o malformato"
                    )
            for column in REQUIRED_COLUMNS:
                row[column] = row[column].strip()
            rows.append(row)

    if URL_COLUMN not in fieldnames:
        fieldnames.append(URL_COLUMN)
        for row in rows:
            row[URL_COLUMN] = ""
    else:
        for row in rows:
            row.setdefault(URL_COLUMN, "")
    return rows, fieldnames


def write_csv_atomic(
    path: Path,
    rows: list[dict[str, str]],
    fieldnames: list[str],
) -> None:
    """Scrive un CSV in un file temporaneo e lo sostituisce atomicamente."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            writer = csv.DictWriter(
                temporary_file,
                fieldnames=fieldnames,
                extrasaction="ignore",
            )
            writer.writeheader()
            writer.writerows(rows)
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)

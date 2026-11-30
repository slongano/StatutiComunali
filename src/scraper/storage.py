"""Persistenza atomica dei file e dei metadati associati."""

import hashlib
import json
import os
import re
import unicodedata
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def sanitized_filename_base(
    title: str,
    max_length: int,
    fallback: str,
) -> str:
    """Converte un titolo in un nome file sicuro e leggibile."""
    normalized = unicodedata.normalize("NFKD", title)
    ascii_title = normalized.encode("ascii", "ignore").decode("ascii")
    filename = re.sub(r"[^A-Za-z0-9]+", "_", ascii_title).strip("_")
    filename = filename[:max_length].rstrip("_")
    return filename or fallback


def save_document(
    content: bytes,
    metadata: dict[str, Any],
    downloads_dir: Path,
    scraper_settings: Mapping[str, Any],
    *,
    force: bool,
) -> dict[str, Any]:
    """Salva un documento e il JSON dei metadati tramite sostituzione atomica."""
    slug = str(metadata["slug"])
    commune_dir = downloads_dir / slug
    commune_dir.mkdir(parents=True, exist_ok=True)

    if metadata["tipo_documento"] == "statuto":
        base_name = str(scraper_settings["statute_filename"])
    else:
        base_name = sanitized_filename_base(
            str(metadata["titolo_ufficiale"]),
            int(scraper_settings["max_filename_length"]),
            str(metadata["tipo_documento"]),
        )
    extension = str(metadata["estensione_file"])
    filename = f"{base_name}{extension}"
    document_path = commune_dir / filename
    metadata_path = commune_dir / (base_name + str(scraper_settings["metadata_suffix"]))

    previous_hash = (
        _sha256(document_path.read_bytes()) if document_path.is_file() else None
    )
    current_hash = str(metadata["hash_sha256"])
    if previous_hash == current_hash and not force:
        status = "invariato"
    else:
        status = "aggiornato" if previous_hash is not None else "scaricato"
        _atomic_write(
            document_path,
            content,
            str(scraper_settings["partial_suffix"]),
        )

    saved_metadata = dict(metadata)
    saved_metadata.pop("estensione_file", None)
    saved_metadata["nome_file"] = filename
    saved_metadata["stato"] = status
    _atomic_write(
        metadata_path,
        (json.dumps(saved_metadata, ensure_ascii=False, indent=2) + "\n").encode(
            "utf-8"
        ),
        str(scraper_settings["partial_suffix"]),
    )
    return saved_metadata


def write_json_atomically(
    path: Path,
    value: Mapping[str, Any],
    partial_suffix: str,
) -> None:
    """Scrive JSON UTF-8 mantenendo un file completo anche se interrotto."""
    _atomic_write(
        path,
        (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
        partial_suffix,
    )


def write_bytes_atomically(path: Path, content: bytes, partial_suffix: str) -> None:
    """Espone la scrittura atomica anche ai report non JSON."""
    _atomic_write(path, content, partial_suffix)


def _atomic_write(path: Path, content: bytes, partial_suffix: str) -> None:
    """Scrive un file temporaneo accanto alla destinazione e lo rinomina."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial_path = path.with_name(path.name + partial_suffix)
    try:
        with partial_path.open("wb") as file_handle:
            file_handle.write(content)
            file_handle.flush()
            os.fsync(file_handle.fileno())
        partial_path.replace(path)
    finally:
        partial_path.unlink(missing_ok=True)


def _sha256(content: bytes) -> str:
    """Restituisce l'impronta SHA-256 di un contenuto."""
    return hashlib.sha256(content).hexdigest()

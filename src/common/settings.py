"""Caricamento delle impostazioni condivise del progetto."""

from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


def project_root() -> Path:
    """Restituisce la radice del repository indipendentemente dalla directory corrente."""
    return Path(__file__).resolve().parents[2]


def load_settings(settings_path: Path | None = None) -> dict[str, Any]:
    """Carica le impostazioni YAML e le variabili d'ambiente del progetto."""
    root = project_root()
    load_dotenv(root / ".env", override=False)
    path = settings_path or root / "config" / "settings.yaml"
    try:
        with path.open(encoding="utf-8") as settings_file:
            settings = yaml.safe_load(settings_file)
    except yaml.YAMLError as error:
        raise ValueError(f"Configurazione YAML non valida in {path}: {error}") from error
    if not isinstance(settings, dict):
        raise TypeError(f"Il file di configurazione {path} deve contenere una mappa YAML.")
    return settings


def resolve_project_path(path: str | Path) -> Path:
    """Risolve un percorso relativo rispetto alla radice del repository."""
    candidate = Path(path)
    return candidate if candidate.is_absolute() else project_root() / candidate

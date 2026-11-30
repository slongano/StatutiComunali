"""Componenti condivisi dai moduli del progetto."""

from .logging_config import configure_logging
from .settings import load_settings, project_root, resolve_project_path
from .slug import normalize_slug

__all__ = [
    "configure_logging",
    "load_settings",
    "normalize_slug",
    "project_root",
    "resolve_project_path",
]

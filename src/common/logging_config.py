"""Configurazione condivisa del logging."""

import logging
from collections.abc import Mapping
from typing import Any


def configure_logging(settings: Mapping[str, Any]) -> None:
    """Configura il logging standard usando l'eventuale sezione YAML dedicata."""
    logging_settings = settings.get("logging", {})
    if not isinstance(logging_settings, Mapping):
        raise TypeError("La sezione 'logging' di settings.yaml deve essere una mappa.")
    level_name = str(logging_settings.get("level", "INFO")).upper()
    level = logging.getLevelNamesMapping().get(level_name)
    if level is None:
        raise ValueError(f"Livello di logging non valido: {level_name}")
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

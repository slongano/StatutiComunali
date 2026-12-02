"""Client HTTP con le impostazioni e i limiti di richiesta del progetto."""

import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import requests


class ScraperHTTPError(ValueError):
    """Errore di URL o risposta HTTP durante la navigazione."""


class HttpClient:
    """Applica user agent, timeout e intervallo minimo tra le richieste."""

    def __init__(
        self,
        settings: Mapping[str, Any],
        session: requests.Session | None = None,
    ) -> None:
        """Inizializza il client usando la sezione HTTP di configurazione."""
        self._settings = settings
        self._owns_session = session is None
        self._session = session if session is not None else requests.Session()
        self._last_request_at: float | None = None

    def get(self, url: str) -> requests.Response:
        """Esegue una GET dopo aver verificato lo schema dell'URL."""
        self._validate_url(url)
        self._wait_before_request()
        return self._session.get(
            url,
            headers={"User-Agent": str(self._settings.get("user_agent", ""))},
            timeout=float(self._settings.get("request_timeout_sec", 20)),
            allow_redirects=True,
        )

    def post(
        self,
        url: str,
        data: Mapping[str, str],
        *,
        multipart: bool = False,
    ) -> requests.Response:
        """Esegue una POST dopo aver verificato lo schema dell'URL."""
        self._validate_url(url)
        self._wait_before_request()
        request_data: dict[str, Any] = {
            "headers": {"User-Agent": str(self._settings.get("user_agent", ""))},
            "timeout": float(self._settings.get("request_timeout_sec", 20)),
            "allow_redirects": True,
        }
        if multipart:
            request_data["files"] = [
                (name, (None, value)) for name, value in data.items()
            ]
        else:
            request_data["data"] = data
        return self._session.post(
            url,
            **request_data,
        )

    def _validate_url(self, url: str) -> None:
        try:
            parsed_url = urlsplit(url)
        except ValueError as error:
            raise ScraperHTTPError(f"URL non valido: {url}") from error
        allowed_schemes = self._settings.get("allowed_url_schemes", ["http", "https"])
        if parsed_url.scheme not in allowed_schemes or not parsed_url.netloc:
            raise ScraperHTTPError(f"Schema o host URL non consentito: {url}")

    def _wait_before_request(self) -> None:
        delay = float(self._settings.get("delay_between_requests_sec", 0))
        if self._last_request_at is not None and delay > 0:
            elapsed = time.monotonic() - self._last_request_at
            if elapsed < delay:
                time.sleep(delay - elapsed)

        self._last_request_at = time.monotonic()

    def close(self) -> None:
        """Chiude la sessione se è stata creata dal client."""
        if self._owns_session:
            self._session.close()

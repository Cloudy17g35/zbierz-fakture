"""Ustawienia aplikacji: środowiska KSeF i katalog danych lokalnych."""

from __future__ import annotations

import os
from pathlib import Path

KSEF_ENVIRONMENTS: dict[str, dict[str, str]] = {
    "prod": {"label": "produkcyjne", "url": "https://api.ksef.mf.gov.pl/v2"},
    "demo": {"label": "przedprodukcyjne (demo)", "url": "https://api-demo.ksef.mf.gov.pl/v2"},
    "test": {"label": "testowe", "url": "https://api-test.ksef.mf.gov.pl/v2"},
}

DEFAULT_ENV = "prod"

# KSeF pozwala pytać o maksymalnie 100 dni naraz; przy pierwszym pobraniu bierzemy 90.
INITIAL_SYNC_DAYS = 90

KEYRING_SERVICE = "zbierz-fakture"


def data_dir() -> Path:
    """Katalog na lokalną pamięć podręczną faktur (bez sekretów)."""
    override = os.environ.get("ZBIERZ_FAKTURE_DATA_DIR")
    path = Path(override) if override else Path.home() / ".zbierz-fakture"
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path

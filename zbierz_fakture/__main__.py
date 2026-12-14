"""Uruchomienie: `python -m zbierz_fakture` albo `zbierz-fakture`."""

from __future__ import annotations

import argparse
import tempfile
import threading
import webbrowser
from pathlib import Path

import uvicorn

from . import config
from .app import create_app
from .demo import DemoKsefClient
from .service import InvoiceService, LocalStore, TokenVault


class _MemoryKeyring:
    def __init__(self):
        self._data: dict[tuple[str, str], str] = {}

    def set_password(self, service: str, user: str, password: str) -> None:
        self._data[(service, user)] = password

    def get_password(self, service: str, user: str) -> str | None:
        return self._data.get((service, user))

    def delete_password(self, service: str, user: str) -> None:
        self._data.pop((service, user), None)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="zbierz-fakture", description="Podgląd faktur zakupowych z KSeF.")
    parser.add_argument("--port", type=int, default=8765, help="port lokalnego serwera (domyślnie 8765)")
    parser.add_argument("--demo", action="store_true", help="przykładowe faktury, bez łączenia z KSeF")
    parser.add_argument("--no-browser", action="store_true", help="nie otwieraj przeglądarki")
    args = parser.parse_args(argv)

    if args.demo:
        store = LocalStore(Path(tempfile.mkdtemp(prefix="zbierz-fakture-demo-")))
        service = InvoiceService(store, TokenVault(_MemoryKeyring()), client_factory=lambda url: DemoKsefClient(url))
    else:
        service = InvoiceService(LocalStore(config.data_dir()), TokenVault())

    app = create_app(service, port=args.port, demo=args.demo)
    url = f"http://127.0.0.1:{args.port}/"
    print(f"Zbierz fakturę działa pod adresem {url}" + (" (tryb demonstracyjny)" if args.demo else ""))
    if not args.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    # Tylko 127.0.0.1: aplikacja nie jest widoczna w sieci.
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()

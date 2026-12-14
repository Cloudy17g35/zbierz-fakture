"""Logika aplikacji: logowanie, pęk kluczy, synchronizacja i lokalna pamięć faktur."""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import keyring
import keyring.errors

from . import config
from .invoice_parser import parse_invoice_xml
from .ksef_client import KsefClient, KsefError, KsefRateLimited
from .nip import is_valid_nip, normalize_nip


class LoginError(Exception):
    pass


@dataclass
class SyncResult:
    new_invoices: int
    pending_details: int
    message: str | None = None


class TokenVault:
    """Trzyma token KSeF w pęku kluczy systemu (Keychain, Credential Manager, Secret Service)."""

    def __init__(self, backend: Any = keyring):
        self._backend = backend

    def save(self, nip: str, token: str) -> None:
        self._backend.set_password(config.KEYRING_SERVICE, nip, token)

    def load(self, nip: str) -> str | None:
        try:
            return self._backend.get_password(config.KEYRING_SERVICE, nip)
        except keyring.errors.KeyringError:
            return None

    def delete(self, nip: str) -> None:
        try:
            self._backend.delete_password(config.KEYRING_SERVICE, nip)
        except keyring.errors.KeyringError:
            pass


class LocalStore:
    """Pliki JSON w ~/.zbierz-fakture: ustawienia (NIP, środowisko) i pamięć faktur. Bez sekretów."""

    def __init__(self, directory: Path):
        self.directory = directory

    def _read(self, name: str) -> dict[str, Any]:
        path = self.directory / name
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _write(self, name: str, data: dict[str, Any]) -> None:
        path = self.directory / name
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        tmp.replace(path)

    def settings(self) -> dict[str, Any]:
        return self._read("settings.json")

    def save_settings(self, data: dict[str, Any]) -> None:
        self._write("settings.json", data)

    def cache(self, env: str, nip: str) -> dict[str, Any]:
        return self._read(f"faktury-{env}-{nip}.json")

    def save_cache(self, env: str, nip: str, data: dict[str, Any]) -> None:
        self._write(f"faktury-{env}-{nip}.json", data)

    def delete_cache(self, env: str, nip: str) -> None:
        (self.directory / f"faktury-{env}-{nip}.json").unlink(missing_ok=True)


ClientFactory = Callable[[str], KsefClient]


class InvoiceService:
    def __init__(
        self,
        store: LocalStore,
        vault: TokenVault,
        client_factory: ClientFactory = lambda url: KsefClient(url),
        today: Callable[[], date] = date.today,
    ):
        self.store = store
        self.vault = vault
        self._client_factory = client_factory
        self._today = today
        self._lock = threading.RLock()
        self._client: KsefClient | None = None
        self.nip: str | None = None
        self.env: str = config.DEFAULT_ENV
        self.auto_login_tried = False

    # ---- Stan sesji ---------------------------------------------------------

    @property
    def logged_in(self) -> bool:
        return self._client is not None and self.nip is not None

    def status(self) -> dict[str, Any]:
        settings = self.store.settings()
        remembered = settings.get("nip")
        return {
            "loggedIn": self.logged_in,
            "nip": self.nip,
            "env": self.env,
            "envLabel": config.KSEF_ENVIRONMENTS[self.env]["label"],
            "environments": [{"id": k, "label": v["label"]} for k, v in config.KSEF_ENVIRONMENTS.items()],
            "rememberedNip": remembered,
            "rememberedEnv": settings.get("env", config.DEFAULT_ENV),
            "hasSavedToken": bool(remembered and self.vault.load(remembered)),
            "autoLoginTried": self.auto_login_tried,
        }

    def auto_login(self) -> bool:
        """Raz na uruchomienie: loguje zapamiętanym NIP-em i tokenem z pęku kluczy."""
        with self._lock:
            if self.logged_in:
                return True
            if self.auto_login_tried:
                return False
            self.auto_login_tried = True
            settings = self.store.settings()
            nip = settings.get("nip")
            if not nip or not self.vault.load(nip):
                return False
            self.login(nip, None, settings.get("env", config.DEFAULT_ENV), remember=True)
            return True

    def login(self, nip: str, token: str | None, env: str, remember: bool) -> None:
        nip = normalize_nip(nip)
        if not is_valid_nip(nip):
            raise LoginError("To nie jest poprawny NIP.")
        if env not in config.KSEF_ENVIRONMENTS:
            raise LoginError("Nieznane środowisko KSeF.")
        token = (token or "").strip()
        if not token:
            token = self.vault.load(nip) or ""
            if not token:
                raise LoginError("Wklej token KSeF.")

        client = self._client_factory(config.KSEF_ENVIRONMENTS[env]["url"])
        try:
            client.login_with_ksef_token(nip, token)
        except KsefError as exc:
            client.close()
            raise LoginError(str(exc)) from exc

        if remember:
            try:
                self.vault.save(nip, token)
            except keyring.errors.KeyringError as exc:
                raise LoginError(
                    "Zalogowano, ale nie udało się zapisać tokenu w pęku kluczy systemu. "
                    "Odznacz „Zapamiętaj” albo skonfiguruj pęk kluczy."
                ) from exc
            self.store.save_settings({"nip": nip, "env": env})

        with self._lock:
            if self._client:
                self._client.close()
            self._client = client
            self.nip = nip
            self.env = env

    def logout(self, forget: bool = False) -> None:
        with self._lock:
            # Po ręcznym wylogowaniu nie logujemy się sami aż do następnego uruchomienia.
            self.auto_login_tried = True
            if self._client:
                self._client.logout()
                self._client.close()
            self._client = None
            self.nip = None
            if forget:
                settings = self.store.settings()
                nip = settings.get("nip")
                if nip:
                    self.vault.delete(nip)
                    self.store.delete_cache(settings.get("env", self.env), nip)
                self.store.save_settings({})

    # ---- Faktury ------------------------------------------------------------

    def sync(self) -> SyncResult:
        """Dociąga nowe faktury zakupowe i ich terminy płatności z KSeF."""
        with self._lock:
            if not self.logged_in:
                raise LoginError("Najpierw zaloguj się do KSeF.")
            assert self._client and self.nip
            cache = self.store.cache(self.env, self.nip)
            invoices: dict[str, Any] = cache.get("invoices", {})
            now = datetime.now(timezone.utc)
            last = cache.get("lastPermanentStorageDate")
            if last:
                date_from = datetime.fromisoformat(last.replace("Z", "+00:00"))
            else:
                date_from = now - timedelta(days=config.INITIAL_SYNC_DAYS)
            # KSeF przyjmuje maksymalnie 100 dni.
            date_from = max(date_from, now - timedelta(days=99))

            message = None
            new_count = 0
            try:
                for meta in self._client.query_purchase_invoices(date_from):
                    number = meta["ksefNumber"]
                    if number not in invoices:
                        new_count += 1
                    entry = invoices.get(number, {})
                    entry["meta"] = _slim_meta(meta)
                    invoices[number] = entry
                    stored = meta.get("permanentStorageDate")
                    if stored and (not last or stored > last):
                        last = stored
                self._fetch_details(invoices)
            except KsefRateLimited as exc:
                message = _rate_limit_message(exc.retry_after)
            except KsefError as exc:
                message = str(exc)
            finally:
                cache = {
                    "invoices": invoices,
                    "lastPermanentStorageDate": last,
                    "lastSync": now.isoformat(),
                }
                self.store.save_cache(self.env, self.nip, cache)

            pending = sum(1 for inv in invoices.values() if "details" not in inv)
            if pending and not message:
                message = f"Terminy płatności dla {pending} faktur dociągnę przy następnym odświeżeniu."
            return SyncResult(new_invoices=new_count, pending_details=pending, message=message)

    def _fetch_details(self, invoices: dict[str, Any]) -> None:
        assert self._client
        for number, entry in sorted(invoices.items(), key=lambda kv: kv[1]["meta"].get("issueDate") or "", reverse=True):
            if "details" in entry:
                continue
            xml = self._client.get_invoice_xml(number)
            try:
                info = parse_invoice_xml(xml)
            except Exception:  # noqa: BLE001 - uszkodzony XML nie może zatrzymać całej listy
                entry["details"] = {"error": "Nie udało się odczytać treści faktury."}
                continue
            entry["details"] = {
                "dueDate": info.due_date.isoformat() if info.due_date else None,
                "dueDates": [d.isoformat() for d in info.due_dates],
                "dueDescription": info.due_description,
                "paid": info.paid,
                "paidDate": info.paid_date.isoformat() if info.paid_date else None,
                "partiallyPaid": info.partially_paid,
                "bankAccounts": info.bank_accounts,
                "sellerName": info.seller_name,
            }

    def invoices(self, page: int = 1, filter: str = "unpaid") -> dict[str, Any]:
        if not self.logged_in:
            raise LoginError("Najpierw zaloguj się do KSeF.")
        assert self.nip
        cache = self.store.cache(self.env, self.nip)
        return build_invoice_view(cache, self._today(), page=page, filter=filter)

    def set_paid(self, ksef_number: str, paid: bool) -> None:
        """Ręczne oznaczenie zapłaty (KSeF nie wie, że zapłaciłeś przelewem). Zapisywane tylko lokalnie."""
        with self._lock:
            if not self.logged_in:
                raise LoginError("Najpierw zaloguj się do KSeF.")
            assert self.nip
            cache = self.store.cache(self.env, self.nip)
            entry = (cache.get("invoices") or {}).get(ksef_number)
            if entry is None:
                raise KeyError(ksef_number)
            if paid:
                entry["markedPaid"] = self._today().isoformat()
            else:
                entry.pop("markedPaid", None)
            self.store.save_cache(self.env, self.nip, cache)


def _slim_meta(meta: dict[str, Any]) -> dict[str, Any]:
    seller = meta.get("seller") or {}
    return {
        "ksefNumber": meta.get("ksefNumber"),
        "invoiceNumber": meta.get("invoiceNumber"),
        "issueDate": meta.get("issueDate"),
        "permanentStorageDate": meta.get("permanentStorageDate"),
        "sellerNip": seller.get("nip"),
        "sellerName": seller.get("name"),
        "grossAmount": meta.get("grossAmount"),
        "currency": meta.get("currency") or "PLN",
        "invoiceType": meta.get("invoiceType"),
    }


def _rate_limit_message(retry_after: int | None) -> str:
    if retry_after:
        minutes = max(1, round(retry_after / 60))
        return f"KSeF chwilowo ogranicza liczbę zapytań. Reszta faktur dociągnie się za ok. {minutes} min."
    return "KSeF chwilowo ogranicza liczbę zapytań. Spróbuj odświeżyć za kilka minut."


PAGE_SIZE = 10
FILTERS = ("unpaid", "paid", "all")


def build_invoice_view(
    cache: dict[str, Any], today: date, page: int = 1, page_size: int = PAGE_SIZE, filter: str = "unpaid"
) -> dict[str, Any]:
    """Strona listy faktur (filtr zapłacone/niezapłacone), od najnowszych, z podsumowaniem kwot."""
    if filter not in FILTERS:
        filter = "unpaid"
    rows = []
    for entry in (cache.get("invoices") or {}).values():
        meta = entry.get("meta") or {}
        details = entry.get("details")
        due = details.get("dueDate") if details else None
        days_left = (date.fromisoformat(due) - today).days if due else None
        paid_on_invoice = bool(details and details.get("paid"))
        marked_paid = entry.get("markedPaid")
        paid = paid_on_invoice or bool(marked_paid)
        if paid:
            status = "paid"
        elif details is None:
            status = "loading"
        elif days_left is None:
            status = "no_due_date"
        elif days_left < 0:
            status = "overdue"
        elif days_left <= 7:
            status = "soon"
        else:
            status = "later"
        rows.append(
            {
                "ksefNumber": meta.get("ksefNumber"),
                "invoiceNumber": meta.get("invoiceNumber"),
                "issueDate": meta.get("issueDate"),
                "permanentStorageDate": meta.get("permanentStorageDate"),
                "sellerName": meta.get("sellerName") or (details or {}).get("sellerName") or meta.get("sellerNip"),
                "sellerNip": meta.get("sellerNip"),
                "grossAmount": meta.get("grossAmount"),
                "currency": meta.get("currency") or "PLN",
                "dueDate": due,
                "dueDescription": (details or {}).get("dueDescription"),
                "daysLeft": days_left,
                "status": status,
                "paidSource": ("invoice" if paid_on_invoice else "manual") if paid else None,
                "markedPaidAt": marked_paid,
                "bankAccounts": (details or {}).get("bankAccounts") or [],
            }
        )

    rows.sort(key=lambda r: (r["issueDate"] or "", r["permanentStorageDate"] or "", r["ksefNumber"] or ""), reverse=True)

    def total(statuses: set[str]) -> dict[str, float]:
        sums: dict[str, float] = {}
        for r in rows:
            if r["status"] in statuses and r["grossAmount"] is not None:
                sums[r["currency"]] = round(sums.get(r["currency"], 0.0) + float(r["grossAmount"]), 2)
        return sums

    counts = {
        "all": len(rows),
        "paid": sum(1 for r in rows if r["status"] == "paid"),
    }
    counts["unpaid"] = counts["all"] - counts["paid"]
    if filter == "paid":
        visible = [r for r in rows if r["status"] == "paid"]
    elif filter == "unpaid":
        visible = [r for r in rows if r["status"] != "paid"]
    else:
        visible = rows

    total_count = len(visible)
    page_count = max(1, -(-total_count // page_size))
    page = min(max(1, page), page_count)
    start = (page - 1) * page_size

    week_end = today + timedelta(days=7)
    return {
        "today": today.isoformat(),
        "weekEnd": week_end.isoformat(),
        "lastSync": cache.get("lastSync"),
        "filter": filter,
        "counts": counts,
        "invoices": visible[start : start + page_size],
        "page": page,
        "pageSize": page_size,
        "pageCount": page_count,
        "total": total_count,
        "summary": {
            "overdue": total({"overdue"}),
            "soon": total({"soon"}),
            "unpaid": total({"overdue", "soon", "later", "no_due_date", "loading"}),
        },
    }

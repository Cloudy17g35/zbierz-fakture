"""Klient KSeF API 2.0: logowanie tokenem KSeF i pobieranie faktur zakupowych.

Przebieg logowania (dokumentacja: github.com/CIRFMF/ksef-docs, uwierzytelnianie.md):
1. POST /auth/challenge                -> challenge + timestampMs
2. token|timestampMs szyfrowany RSA-OAEP (SHA-256) kluczem publicznym KSeF
   z GET /security/public-key-certificates (usage = KsefTokenEncryption)
3. POST /auth/ksef-token               -> authenticationToken + referenceNumber
4. GET  /auth/{referenceNumber}        -> czekamy na status 200
5. POST /auth/token/redeem             -> accessToken + refreshToken
6. POST /auth/token/refresh            -> nowy accessToken, gdy stary wygasa
"""

from __future__ import annotations

import base64
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

AUTH_IN_PROGRESS = 100
AUTH_SUCCESS = 200


class KsefError(Exception):
    """Błąd zwrócony przez KSeF albo problem z połączeniem."""

    def __init__(self, message: str, status_code: int | None = None, retry_after: int | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


class KsefRateLimited(KsefError):
    """KSeF odpowiedział 429: przekroczony limit zapytań."""


@dataclass
class TokenInfo:
    token: str
    valid_until: datetime

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> "TokenInfo":
        return cls(token=data["token"], valid_until=_parse_dt(data["validUntil"]))

    def expires_within(self, seconds: int) -> bool:
        return datetime.now(timezone.utc) + timedelta(seconds=seconds) >= self.valid_until


def _parse_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def encrypt_ksef_token(ksef_token: str, timestamp_ms: int, certificate_der: bytes) -> str:
    """Szyfruje `token|timestampMs` kluczem publicznym KSeF (RSA-OAEP, SHA-256, MGF1)."""
    cert = x509.load_der_x509_certificate(certificate_der)
    public_key = cert.public_key()
    if not isinstance(public_key, rsa.RSAPublicKey):
        raise KsefError("Nieobsługiwany typ klucza publicznego KSeF (oczekiwano RSA).")
    plaintext = f"{ksef_token}|{timestamp_ms}".encode("utf-8")
    ciphertext = public_key.encrypt(
        plaintext,
        padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )
    return base64.b64encode(ciphertext).decode("ascii")


class KsefClient:
    def __init__(
        self,
        base_url: str,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        auth_poll_timeout: float = 60.0,
    ):
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(30.0),
            transport=transport,
            headers={"Accept": "application/json", "User-Agent": "zbierz-fakture/0.1"},
        )
        self._sleep = sleep
        self._auth_poll_timeout = auth_poll_timeout
        self._ksef_token: str | None = None
        self._nip: str | None = None
        self.access_token: TokenInfo | None = None
        self.refresh_token: TokenInfo | None = None

    def close(self) -> None:
        self._http.close()

    # ---- HTTP ---------------------------------------------------------------

    def _request(self, method: str, path: str, *, bearer: str | None = None, **kwargs: Any) -> httpx.Response:
        headers = kwargs.pop("headers", {}) or {}
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        try:
            response = self._http.request(method, path, headers=headers, **kwargs)
        except httpx.HTTPError as exc:
            raise KsefError(f"Nie udało się połączyć z KSeF ({exc.__class__.__name__}).") from exc
        if response.status_code == 429:
            retry_after = _retry_after_seconds(response)
            raise KsefRateLimited(
                "KSeF ogranicza liczbę zapytań. Spróbuj ponownie później.",
                status_code=429,
                retry_after=retry_after,
            )
        if response.status_code >= 400:
            raise KsefError(_error_message(response), status_code=response.status_code)
        return response

    # ---- Logowanie ----------------------------------------------------------

    def _token_encryption_certificate(self) -> tuple[bytes, str | None]:
        certs = self._request("GET", "/security/public-key-certificates").json()
        now = datetime.now(timezone.utc)
        candidates = []
        for cert in certs:
            if "KsefTokenEncryption" not in (cert.get("usage") or []):
                continue
            valid_from = _parse_dt(cert["validFrom"])
            valid_to = _parse_dt(cert["validTo"])
            if valid_from <= now <= valid_to:
                candidates.append((valid_from, cert))
        if not candidates:
            raise KsefError("KSeF nie udostępnił ważnego klucza do szyfrowania tokenu.")
        _, cert = max(candidates, key=lambda item: item[0])
        return base64.b64decode(cert["certificate"]), cert.get("publicKeyId")

    def login_with_ksef_token(self, nip: str, ksef_token: str) -> None:
        """Pełne uwierzytelnienie tokenem KSeF w kontekście podanego NIP."""
        challenge = self._request("POST", "/auth/challenge").json()
        cert_der, public_key_id = self._token_encryption_certificate()
        encrypted = encrypt_ksef_token(ksef_token, int(challenge["timestampMs"]), cert_der)

        body: dict[str, Any] = {
            "challenge": challenge["challenge"],
            "contextIdentifier": {"type": "Nip", "value": nip},
            "encryptedToken": encrypted,
        }
        if public_key_id:
            body["publicKeyId"] = public_key_id
        init = self._request("POST", "/auth/ksef-token", json=body).json()
        auth_token = init["authenticationToken"]["token"]
        reference = init["referenceNumber"]

        self._wait_for_auth(reference, auth_token)

        tokens = self._request("POST", "/auth/token/redeem", bearer=auth_token).json()
        self.access_token = TokenInfo.from_api(tokens["accessToken"])
        self.refresh_token = TokenInfo.from_api(tokens["refreshToken"])
        self._ksef_token = ksef_token
        self._nip = nip

    def _wait_for_auth(self, reference: str, auth_token: str) -> None:
        deadline = time.monotonic() + self._auth_poll_timeout
        delay = 0.5
        while True:
            status = self._request("GET", f"/auth/{reference}", bearer=auth_token).json()["status"]
            code = int(status.get("code", 0))
            if code == AUTH_SUCCESS:
                return
            if code != AUTH_IN_PROGRESS:
                details = "; ".join(status.get("details") or [])
                message = status.get("description") or "Uwierzytelnienie nie powiodło się."
                raise KsefError(f"{message} {details}".strip(), status_code=code)
            if time.monotonic() >= deadline:
                raise KsefError("KSeF zbyt długo potwierdza logowanie. Spróbuj ponownie.")
            self._sleep(delay)
            delay = min(delay * 2, 4.0)

    def _ensure_access_token(self) -> str:
        if self.access_token and not self.access_token.expires_within(60):
            return self.access_token.token
        if self.refresh_token and not self.refresh_token.expires_within(60):
            try:
                data = self._request("POST", "/auth/token/refresh", bearer=self.refresh_token.token).json()
                self.access_token = TokenInfo.from_api(data["accessToken"])
                return self.access_token.token
            except KsefRateLimited:
                raise
            except KsefError:
                pass
        if self._ksef_token and self._nip:
            self.login_with_ksef_token(self._nip, self._ksef_token)
            assert self.access_token is not None
            return self.access_token.token
        raise KsefError("Sesja KSeF wygasła. Zaloguj się ponownie.", status_code=401)

    def logout(self) -> None:
        """Zamyka bieżącą sesję uwierzytelnienia w KSeF (najlepiej jak się da)."""
        if self.access_token:
            try:
                self._request("DELETE", "/auth/sessions/current", bearer=self.access_token.token)
            except KsefError:
                pass
        self.access_token = None
        self.refresh_token = None
        self._ksef_token = None
        self._nip = None

    # ---- Faktury ------------------------------------------------------------

    def query_purchase_invoices(self, date_from: datetime, date_to: datetime | None = None) -> list[dict[str, Any]]:
        """Metadane faktur, w których firma jest nabywcą (Subject2), posortowane rosnąco.

        Używa daty trwałego zapisu (PermanentStorage), zgodnie z zaleceniem KSeF
        dla pobierania przyrostowego. Zakres nie może przekraczać 100 dni.
        """
        invoices: list[dict[str, Any]] = []
        current_from = date_from
        page_offset = 0
        while True:
            date_range: dict[str, Any] = {"dateType": "PermanentStorage", "from": _iso(current_from)}
            if date_to:
                date_range["to"] = _iso(date_to)
            body = {"subjectType": "Subject2", "dateRange": date_range}
            data = self._request(
                "POST",
                "/invoices/query/metadata",
                bearer=self._ensure_access_token(),
                params={"sortOrder": "Asc", "pageOffset": page_offset, "pageSize": 250},
                json=body,
            ).json()
            page = data.get("invoices") or []
            invoices.extend(page)
            if not data.get("hasMore"):
                break
            if data.get("isTruncated") and page:
                current_from = _parse_dt(page[-1]["permanentStorageDate"])
                page_offset = 0
            else:
                page_offset += 1
        # Przy zawężaniu zakresu ostatni rekord może się powtórzyć.
        unique: dict[str, dict[str, Any]] = {}
        for inv in invoices:
            unique[inv["ksefNumber"]] = inv
        return list(unique.values())

    def get_invoice_xml(self, ksef_number: str) -> bytes:
        response = self._request(
            "GET",
            f"/invoices/ksef/{ksef_number}",
            bearer=self._ensure_access_token(),
            headers={"Accept": "application/xml"},
        )
        return response.content


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _retry_after_seconds(response: httpx.Response) -> int | None:
    value = response.headers.get("Retry-After")
    if value and value.isdigit():
        return int(value)
    return None


def _error_message(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        exc = data.get("exception") or {}
        details = exc.get("exceptionDetailList") or []
        if details:
            first = details[0]
            text = first.get("exceptionDescription") or ""
            extra = "; ".join(first.get("details") or [])
            return f"KSeF: {text} {extra}".strip()
        for key in ("detail", "title", "message"):
            if data.get(key):
                return f"KSeF: {data[key]}"
    if response.status_code == 401:
        return "KSeF odrzucił logowanie. Sprawdź token i NIP."
    if response.status_code == 403:
        return "Token nie ma uprawnienia do przeglądania faktur (InvoiceRead)."
    return f"KSeF zwrócił błąd HTTP {response.status_code}."

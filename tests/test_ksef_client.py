import base64
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from zbierz_fakture.ksef_client import KsefClient, KsefError, KsefRateLimited

NOW = datetime.now(timezone.utc)


def _iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


@pytest.fixture(scope="module")
def ksef_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "KSeF test")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(NOW - timedelta(days=1))
        .not_valid_after(NOW + timedelta(days=30))
        .sign(key, hashes.SHA256())
    )
    return key, cert.public_bytes(serialization.Encoding.DER)


class FakeKsef:
    """Minimalna atrapa KSeF API 2.0 do testów."""

    def __init__(self, key, cert_der, *, auth_statuses=(100, 200), metadata_pages=None):
        self.key = key
        self.cert_der = cert_der
        self.auth_statuses = list(auth_statuses)
        self.metadata_pages = list(metadata_pages or [{"invoices": [], "hasMore": False, "isTruncated": False}])
        self.calls = []
        self.decrypted_token = None
        self.metadata_requests = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v2")
        self.calls.append((request.method, path))
        auth = request.headers.get("Authorization")
        if path == "/auth/challenge":
            return httpx.Response(200, json={"challenge": "20251010-CR-0000000000-0000000000-00", "timestamp": _iso(NOW), "timestampMs": 1760000000000, "clientIp": "127.0.0.1"})
        if path == "/security/public-key-certificates":
            return httpx.Response(200, json=[
                {"certificate": base64.b64encode(b"stary").decode(), "certificateId": "x", "publicKeyId": "A" * 44, "usage": ["KsefTokenEncryption"], "validFrom": _iso(NOW - timedelta(days=400)), "validTo": _iso(NOW - timedelta(days=1))},
                {"certificate": base64.b64encode(self.cert_der).decode(), "certificateId": "y", "publicKeyId": "B" * 44, "usage": ["KsefTokenEncryption"], "validFrom": _iso(NOW - timedelta(days=1)), "validTo": _iso(NOW + timedelta(days=30))},
                {"certificate": base64.b64encode(b"inny").decode(), "certificateId": "z", "publicKeyId": "C" * 44, "usage": ["SymmetricKeyEncryption"], "validFrom": _iso(NOW - timedelta(days=1)), "validTo": _iso(NOW + timedelta(days=30))},
            ])
        if path == "/auth/ksef-token":
            body = json.loads(request.content)
            assert body["contextIdentifier"] == {"type": "Nip", "value": "5260250274"}
            assert body["publicKeyId"] == "B" * 44
            plain = self.key.decrypt(
                base64.b64decode(body["encryptedToken"]),
                padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
            )
            self.decrypted_token = plain.decode()
            return httpx.Response(202, json={"referenceNumber": "REF-1", "authenticationToken": {"token": "auth-tok", "validUntil": _iso(NOW + timedelta(minutes=10))}})
        if path == "/auth/REF-1":
            assert auth == "Bearer auth-tok"
            code = self.auth_statuses.pop(0)
            desc = {100: "Uwierzytelnianie w toku", 200: "Uwierzytelnianie zakończone sukcesem"}.get(code, "Nieważny token")
            return httpx.Response(200, json={"status": {"code": code, "description": desc}, "startDate": _iso(NOW), "authenticationMethod": "Token", "authenticationMethodInfo": {"category": "Token", "code": "t", "displayName": "Token"}})
        if path == "/auth/token/redeem":
            assert auth == "Bearer auth-tok"
            return httpx.Response(200, json={
                "accessToken": {"token": "access-1", "validUntil": _iso(NOW + timedelta(minutes=15))},
                "refreshToken": {"token": "refresh-1", "validUntil": _iso(NOW + timedelta(days=7))},
            })
        if path == "/auth/token/refresh":
            assert auth == "Bearer refresh-1"
            return httpx.Response(200, json={"accessToken": {"token": "access-2", "validUntil": _iso(NOW + timedelta(minutes=15))}})
        if path == "/invoices/query/metadata":
            assert auth.startswith("Bearer access-")
            self.metadata_requests.append((dict(request.url.params), json.loads(request.content)))
            page = self.metadata_pages.pop(0)
            if page == 429:
                return httpx.Response(429, headers={"Retry-After": "120"}, json={})
            return httpx.Response(200, json=page)
        if path.startswith("/invoices/ksef/"):
            return httpx.Response(200, content=b"<Faktura/>", headers={"Content-Type": "application/xml"})
        if path == "/auth/sessions/current":
            return httpx.Response(204)
        return httpx.Response(404, json={"exception": {"exceptionDetailList": [{"exceptionCode": 1, "exceptionDescription": "Nie ma"}]}})


def _client(fake):
    return KsefClient("https://ksef.example/v2", transport=httpx.MockTransport(fake.handler), sleep=lambda s: None)


def test_logowanie_tokenem_szyfruje_token_z_timestampem(ksef_key):
    fake = FakeKsef(*ksef_key)
    client = _client(fake)
    client.login_with_ksef_token("5260250274", "moj-token")
    assert fake.decrypted_token == "moj-token|1760000000000"
    assert client.access_token.token == "access-1"
    assert client.refresh_token.token == "refresh-1"
    assert fake.calls.count(("GET", "/auth/REF-1")) == 2


def test_logowanie_odrzucone(ksef_key):
    fake = FakeKsef(*ksef_key, auth_statuses=(450,))
    with pytest.raises(KsefError, match="Nieważny token"):
        _client(fake).login_with_ksef_token("5260250274", "zly")


def test_odswiezanie_tokenu_dostepowego(ksef_key):
    fake = FakeKsef(*ksef_key)
    client = _client(fake)
    client.login_with_ksef_token("5260250274", "moj-token")
    client.access_token.valid_until = NOW - timedelta(seconds=1)
    client.query_purchase_invoices(NOW - timedelta(days=30))
    assert ("POST", "/auth/token/refresh") in fake.calls
    assert client.access_token.token == "access-2"


def test_stronicowanie_i_zawezanie_zakresu(ksef_key):
    inv = lambda n, d: {"ksefNumber": n, "permanentStorageDate": _iso(NOW - timedelta(days=d))}
    pages = [
        {"invoices": [inv("A", 5), inv("B", 4)], "hasMore": True, "isTruncated": False},
        {"invoices": [inv("C", 3)], "hasMore": True, "isTruncated": True},
        {"invoices": [inv("C", 3), inv("D", 1)], "hasMore": False, "isTruncated": False},
    ]
    fake = FakeKsef(*ksef_key, metadata_pages=pages)
    client = _client(fake)
    client.login_with_ksef_token("5260250274", "t")
    result = client.query_purchase_invoices(NOW - timedelta(days=30))
    assert [i["ksefNumber"] for i in result] == ["A", "B", "C", "D"]
    params = [p for p, _ in fake.metadata_requests]
    assert [p["pageOffset"] for p in params] == ["0", "1", "0"]
    body = fake.metadata_requests[0][1]
    assert body["subjectType"] == "Subject2"
    assert body["dateRange"]["dateType"] == "PermanentStorage"
    assert fake.metadata_requests[2][1]["dateRange"]["from"].startswith((NOW - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M"))


def test_limit_zapytan(ksef_key):
    fake = FakeKsef(*ksef_key, metadata_pages=[429])
    client = _client(fake)
    client.login_with_ksef_token("5260250274", "t")
    with pytest.raises(KsefRateLimited) as exc:
        client.query_purchase_invoices(NOW - timedelta(days=30))
    assert exc.value.retry_after == 120

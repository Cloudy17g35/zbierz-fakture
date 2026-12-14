from datetime import date

import pytest
from fastapi.testclient import TestClient

from zbierz_fakture.__main__ import _MemoryKeyring
from zbierz_fakture.app import create_app
from zbierz_fakture.demo import DemoKsefClient
from zbierz_fakture.ksef_client import KsefRateLimited
from zbierz_fakture.service import InvoiceService, LocalStore, LoginError, TokenVault, build_invoice_view

TODAY = date(2026, 12, 14)
NIP = "5260250274"


@pytest.fixture
def service(tmp_path):
    return InvoiceService(
        LocalStore(tmp_path),
        TokenVault(_MemoryKeyring()),
        client_factory=lambda url: DemoKsefClient(url, today=TODAY),
        today=lambda: TODAY,
    )


def test_bledny_nip(service):
    with pytest.raises(LoginError, match="NIP"):
        service.login("123", "t", "prod", True)


def test_logowanie_synchronizacja_i_lista(service):
    service.login("526-025-02-74", "token", "prod", remember=True)
    result = service.sync()
    assert result.new_invoices == 8
    assert result.pending_details == 0

    view = service.invoices()
    statuses = [r["status"] for r in view["invoices"]]
    assert statuses == ["overdue", "soon", "soon", "soon", "soon", "later", "later", "later"]
    first = view["invoices"][0]
    assert first["daysLeft"] == -4 and first["dueDate"] == "2026-12-10"
    assert view["summary"]["overdue"] == {"PLN": 1845.0}
    assert view["summary"]["soon"] == {"PLN": 8771.4}
    assert view["summary"]["unpaid"] == {"PLN": 15288.27}

    # Druga synchronizacja nie dubluje faktur.
    assert service.sync().new_invoices == 0


def test_zapamietany_token_pozwala_zalogowac_bez_wklejania(service):
    service.login(NIP, "token", "prod", remember=True)
    service.logout()
    assert service.status()["hasSavedToken"]
    service.login(NIP, "", "prod", remember=True)
    assert service.logged_in
    service.logout(forget=True)
    assert not service.status()["hasSavedToken"]
    with pytest.raises(LoginError, match="token"):
        service.login(NIP, "", "prod", remember=True)


def test_limit_ksef_zostawia_czesc_do_dociagniecia(service, monkeypatch):
    service.login(NIP, "token", "prod", remember=False)
    calls = {"n": 0}
    original = DemoKsefClient.get_invoice_xml

    def limited(self, number):
        calls["n"] += 1
        if calls["n"] > 3:
            raise KsefRateLimited("limit", status_code=429, retry_after=600)
        return original(self, number)

    monkeypatch.setattr(DemoKsefClient, "get_invoice_xml", limited)
    result = service.sync()
    assert result.pending_details == 5
    assert "10 min" in result.message
    view = service.invoices()
    assert sum(r["status"] == "loading" for r in view["invoices"]) == 5

    monkeypatch.setattr(DemoKsefClient, "get_invoice_xml", original)
    assert service.sync().pending_details == 0


def test_widok_faktury_zaplaconej_i_bez_terminu():
    cache = {"invoices": {
        "A": {"meta": {"ksefNumber": "A", "grossAmount": 10, "currency": "PLN"}, "details": {"dueDate": None, "paid": True}},
        "B": {"meta": {"ksefNumber": "B", "grossAmount": 20, "currency": "EUR"}, "details": {"dueDate": None, "dueDescription": "14 dni od dostawy"}},
    }}
    view = build_invoice_view(cache, TODAY)
    assert [r["status"] for r in view["invoices"]] == ["no_due_date", "paid"]
    assert view["summary"]["unpaid"] == {"EUR": 20.0}


def test_api_dziala_tylko_lokalnie(service):
    app = create_app(service, port=8765)
    local = TestClient(app, base_url="http://127.0.0.1:8765")
    assert local.get("/api/status").status_code == 200
    assert local.get("/").status_code == 200

    foreign_host = TestClient(app, base_url="http://evil.example:8765")
    assert foreign_host.get("/api/status").status_code == 403

    no_origin = local.post("/api/login", json={"nip": NIP, "token": "t"})
    assert no_origin.status_code == 403
    bad_origin = local.post("/api/login", json={"nip": NIP, "token": "t"}, headers={"Origin": "https://evil.example"})
    assert bad_origin.status_code == 403


def test_api_logowanie_i_lista(service):
    app = create_app(service, port=8765)
    client = TestClient(app, base_url="http://127.0.0.1:8765", headers={"Origin": "http://127.0.0.1:8765"})
    assert client.get("/api/invoices").status_code == 401
    res = client.post("/api/login", json={"nip": "526-025-02-74", "token": "t", "env": "demo", "remember": True})
    assert res.status_code == 200, res.text
    data = client.get("/api/invoices").json()
    assert len(data["invoices"]) == 8
    status = client.get("/api/status").json()
    assert status["loggedIn"] and status["env"] == "demo"
    assert "token" not in str(status).lower().replace("hassavedtoken", "")
    assert client.post("/api/logout", json={}).status_code == 200
    assert client.get("/api/invoices").status_code == 401

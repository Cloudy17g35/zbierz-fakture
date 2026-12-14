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
    assert result.new_invoices == 23
    assert result.pending_details == 0

    view = service.invoices(filter="all")
    assert (view["page"], view["pageCount"], view["total"]) == (1, 3, 23)
    assert view["counts"] == {"all": 23, "paid": 15, "unpaid": 8}
    assert len(view["invoices"]) == 10
    issue_dates = [r["issueDate"] for r in view["invoices"]]
    assert issue_dates == sorted(issue_dates, reverse=True)
    newest = view["invoices"][0]
    assert newest["dueDate"] == "2027-01-10" and newest["status"] == "later"

    last_page = service.invoices(page=3, filter="all")
    assert len(last_page["invoices"]) == 3
    assert all(r["status"] == "paid" and r["paidSource"] == "invoice" for r in last_page["invoices"])
    assert service.invoices(page=99, filter="all")["page"] == 3

    # Domyślnie tylko niezapłacone.
    unpaid = service.invoices()
    assert unpaid["filter"] == "unpaid" and unpaid["total"] == 8 and unpaid["pageCount"] == 1
    assert [r["status"] for r in unpaid["invoices"]].count("overdue") == 1
    assert service.invoices(filter="paid")["total"] == 15
    assert service.invoices(filter="cokolwiek")["filter"] == "unpaid"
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
    assert result.pending_details == 20
    assert "10 min" in result.message
    loading = sum(r["status"] == "loading" for p in (1, 2, 3) for r in service.invoices(page=p, filter="all")["invoices"])
    assert loading == 20

    monkeypatch.setattr(DemoKsefClient, "get_invoice_xml", original)
    assert service.sync().pending_details == 0


def test_widok_faktury_zaplaconej_i_bez_terminu():
    cache = {"invoices": {
        "A": {"meta": {"ksefNumber": "A", "grossAmount": 10, "currency": "PLN"}, "details": {"dueDate": None, "paid": True}},
        "B": {"meta": {"ksefNumber": "B", "grossAmount": 20, "currency": "EUR"}, "details": {"dueDate": None, "dueDescription": "14 dni od dostawy"}},
    }}
    view = build_invoice_view(cache, TODAY, filter="all")
    assert {r["status"] for r in view["invoices"]} == {"no_due_date", "paid"}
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
    assert data["filter"] == "unpaid" and data["total"] == 8
    page2 = client.get("/api/invoices", params={"page": 2, "filter": "all"}).json()
    assert page2["page"] == 2 and len(page2["invoices"]) == 10

    number = data["invoices"][0]["ksefNumber"]
    assert client.post(f"/api/invoices/{number}/paid", json={"paid": True}).status_code == 200
    after = client.get("/api/invoices").json()
    assert after["total"] == 7 and number not in [r["ksefNumber"] for r in after["invoices"]]
    paid = client.get("/api/invoices", params={"filter": "paid"}).json()
    marked = next(r for r in paid["invoices"] if r["ksefNumber"] == number)
    assert marked["paidSource"] == "manual" and marked["markedPaidAt"] == "2026-12-14"
    assert client.post(f"/api/invoices/{number}/paid", json={"paid": False}).status_code == 200
    assert client.get("/api/invoices").json()["total"] == 8
    assert client.post("/api/invoices/nie-ma/paid", json={"paid": True}).status_code == 404
    status = client.get("/api/status").json()
    assert status["loggedIn"] and status["env"] == "demo"
    assert "token" not in str(status).lower().replace("hassavedtoken", "")
    assert client.post("/api/logout", json={}).status_code == 200
    assert client.get("/api/invoices").status_code == 401


def test_reczne_oznaczenie_zaplaty_zmienia_sumy(service):
    service.login(NIP, "token", "prod", remember=False)
    service.sync()
    overdue = next(r for r in service.invoices()["invoices"] if r["status"] == "overdue")
    service.set_paid(overdue["ksefNumber"], True)
    view = service.invoices()
    assert view["summary"]["overdue"] == {}
    assert view["summary"]["unpaid"] == {"PLN": round(15288.27 - 1845.0, 2)}
    # Oznaczenie przetrwa kolejną synchronizację.
    service.sync()
    assert service.invoices()["counts"]["paid"] == 16


def test_automatyczne_logowanie_z_pek_kluczy(tmp_path):
    vault = TokenVault(_MemoryKeyring())
    make = lambda: InvoiceService(
        LocalStore(tmp_path), vault, client_factory=lambda url: DemoKsefClient(url, today=TODAY), today=lambda: TODAY
    )
    first = make()
    assert not first.auto_login()  # nic nie zapisano
    first.auto_login_tried = False
    first.login(NIP, "token", "demo", remember=True)

    # Kolejne uruchomienie aplikacji: loguje się samo.
    second = make()
    assert second.auto_login()
    assert second.logged_in and second.nip == NIP and second.env == "demo"

    # Po ręcznym wylogowaniu nie loguje się samo do końca tego uruchomienia.
    second.logout()
    assert not second.auto_login()

    # Bez zapamiętania nie ma automatycznego logowania.
    third = InvoiceService(LocalStore(tmp_path / "inny"), TokenVault(_MemoryKeyring()), client_factory=lambda url: DemoKsefClient(url))
    third.login(NIP, "token", "prod", remember=False)
    fourth = InvoiceService(LocalStore(tmp_path / "inny"), TokenVault(_MemoryKeyring()))
    assert not fourth.auto_login()

from datetime import date
from pathlib import Path

from zbierz_fakture.invoice_parser import parse_invoice_xml

FIXTURES = Path(__file__).parent / "fixtures"
NS = 'xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/"'


def _invoice(platnosc: str) -> str:
    return f'<Faktura {NS}><Podmiot1><DaneIdentyfikacyjne><NIP>1111111111</NIP><Nazwa>ACME</Nazwa></DaneIdentyfikacyjne></Podmiot1><Fa>{platnosc}</Fa></Faktura>'


def test_raty_bierze_najwczesniejszy_termin_i_rachunek():
    info = parse_invoice_xml((FIXTURES / "fa3-raty.xml").read_bytes())
    assert info.due_date == date(2026, 12, 15)
    assert info.due_dates == [date(2027, 1, 15), date(2026, 12, 15)]
    assert info.bank_accounts == ["11222233334444555566667777"]
    assert info.seller_name == "Przykładowy Sprzedawca Sp. z o.o."
    assert not info.paid


def test_zaplacono_przy_wystawieniu():
    info = parse_invoice_xml(_invoice("<Platnosc><Zaplacono>1</Zaplacono><DataZaplaty>2026-12-01</DataZaplaty></Platnosc>"))
    assert info.paid
    assert info.paid_date == date(2026, 12, 1)
    assert info.due_date is None


def test_zaplata_czesciowa():
    partial = parse_invoice_xml(_invoice(
        "<Platnosc><ZnacznikZaplatyCzesciowej>1</ZnacznikZaplatyCzesciowej>"
        "<ZaplataCzesciowa><KwotaZaplatyCzesciowej>10</KwotaZaplatyCzesciowej><DataZaplatyCzesciowej>2026-12-01</DataZaplatyCzesciowej></ZaplataCzesciowa>"
        "<TerminPlatnosci><Termin>2026-12-20</Termin></TerminPlatnosci></Platnosc>"
    ))
    assert partial.partially_paid and not partial.paid
    assert partial.due_date == date(2026, 12, 20)


def test_opis_terminu_bez_daty():
    info = parse_invoice_xml(_invoice(
        "<Platnosc><TerminPlatnosci><TerminOpis><Ilosc>14</Ilosc><Jednostka>dni</Jednostka>"
        "<ZdarzeniePoczatkowe>od dostawy</ZdarzeniePoczatkowe></TerminOpis></TerminPlatnosci></Platnosc>"
    ))
    assert info.due_date is None
    assert info.due_description == "14 dni od dostawy"


def test_brak_sekcji_platnosc():
    info = parse_invoice_xml(_invoice("<P_1>2026-12-01</P_1>"))
    assert info.due_date is None and not info.paid
    assert info.seller_name == "ACME"

"""Tryb demonstracyjny: udaje KSeF z przykładowymi fakturami, bez łączenia się z internetem."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from .ksef_client import KsefError

# (sprzedawca, NIP sprzedawcy, numer faktury, kwota brutto, termin względem dziś w dniach)
_SAMPLE = [
    ("Drukarnia Nowak Sp. z o.o.", "5213008712", "FV/2026/12/118", 1845.00, -4),
    ("Serwerownia Północ Sp. z o.o.", "5842710933", "0457/12/2026", 369.00, 0),
    ("Biuro Rachunkowe Kowalczyk", "7010455821", "FA 2026/1204", 1230.00, 2),
    ("Hurtownia Elektryczna Volt s.c.", "6762319004", "F/882/2026", 4712.40, 4),
    ("Kancelaria Radcy Prawnego M. Wiśniewska", "1132098456", "12/2026/KS", 2460.00, 7),
    ("Paliwa Mazowsze Sp. z o.o.", "5272801146", "FV 3391/12/26", 612.87, 14),
    ("Studio Graficzne Pion", "9512230187", "FS-2026-0712", 3075.00, 22),
    ("Coworking Przystań", "7123345609", "2026/12/0045", 984.00, 27),
]

DEMO_TOKEN_HINT = "demo"


def _ksef_number(seller_nip: str, issued: date, index: int) -> str:
    return f"{seller_nip}-{issued:%Y%m%d}-{index:012X}-{index * 7 % 256:02X}"


def sample_invoice_xml(seller: str, seller_nip: str, number: str, amount: float, issued: date, due: date) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Faktura xmlns="http://crd.gov.pl/wzor/2025/06/25/13775/">
  <Naglowek><KodFormularza kodSystemowy="FA (3)" wersjaSchemy="1-0E">FA</KodFormularza><WariantFormularza>3</WariantFormularza></Naglowek>
  <Podmiot1><DaneIdentyfikacyjne><NIP>{seller_nip}</NIP><Nazwa>{seller}</Nazwa></DaneIdentyfikacyjne></Podmiot1>
  <Fa>
    <KodWaluty>PLN</KodWaluty>
    <P_1>{issued.isoformat()}</P_1>
    <P_2>{number}</P_2>
    <P_15>{amount:.2f}</P_15>
    <Platnosc>
      <TerminPlatnosci><Termin>{due.isoformat()}</Termin></TerminPlatnosci>
      <FormaPlatnosci>6</FormaPlatnosci>
      <RachunekBankowy><NrRB>00000000000000000000000000</NrRB></RachunekBankowy>
    </Platnosc>
  </Fa>
</Faktura>"""


class DemoKsefClient:
    """Ma ten sam interfejs co KsefClient."""

    def __init__(self, base_url: str = "demo", today: date | None = None):
        self.base_url = base_url
        today = today or date.today()
        self._invoices: list[dict[str, Any]] = []
        self._xml: dict[str, str] = {}
        stored = datetime.now(timezone.utc) - timedelta(days=10)
        for i, (seller, nip, number, amount, due_in) in enumerate(_SAMPLE, start=1):
            due = today + timedelta(days=due_in)
            issued = due - timedelta(days=14)
            ksef_number = _ksef_number(nip, issued, i * 977_123)
            self._invoices.append(
                {
                    "ksefNumber": ksef_number,
                    "invoiceNumber": number,
                    "issueDate": issued.isoformat(),
                    "permanentStorageDate": (stored + timedelta(hours=i)).isoformat().replace("+00:00", "Z"),
                    "seller": {"nip": nip, "name": seller},
                    "grossAmount": amount,
                    "currency": "PLN",
                    "invoiceType": "Vat",
                }
            )
            self._xml[ksef_number] = sample_invoice_xml(seller, nip, number, amount, issued, due)

    def login_with_ksef_token(self, nip: str, ksef_token: str) -> None:
        if not ksef_token:
            raise KsefError("Wklej dowolny tekst jako token, to tryb demonstracyjny.")

    def logout(self) -> None:
        pass

    def close(self) -> None:
        pass

    def query_purchase_invoices(self, date_from: datetime, date_to: datetime | None = None) -> list[dict[str, Any]]:
        return [
            inv
            for inv in self._invoices
            if datetime.fromisoformat(inv["permanentStorageDate"].replace("Z", "+00:00")) >= date_from
        ]

    def get_invoice_xml(self, ksef_number: str) -> bytes:
        return self._xml[ksef_number].encode("utf-8")

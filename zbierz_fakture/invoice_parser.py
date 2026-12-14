"""Odczyt terminu płatności i danych sprzedawcy z XML faktury KSeF (FA(2), FA(3))."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date


@dataclass
class PaymentInfo:
    due_dates: list[date] = field(default_factory=list)
    due_description: str | None = None
    paid: bool = False
    paid_date: date | None = None
    partially_paid: bool = False
    bank_accounts: list[str] = field(default_factory=list)
    seller_name: str | None = None

    @property
    def due_date(self) -> date | None:
        """Najwcześniejszy termin płatności (faktura może mieć kilka rat)."""
        return min(self.due_dates) if self.due_dates else None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(parent: ET.Element | None, name: str) -> ET.Element | None:
    if parent is None:
        return None
    for el in parent:
        if _local(el.tag) == name:
            return el
    return None


def _children(parent: ET.Element | None, name: str) -> list[ET.Element]:
    if parent is None:
        return []
    return [el for el in parent if _local(el.tag) == name]


def _text(parent: ET.Element | None, name: str) -> str | None:
    el = _child(parent, name)
    if el is None or el.text is None:
        return None
    value = el.text.strip()
    return value or None


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def parse_invoice_xml(xml: bytes | str) -> PaymentInfo:
    """Wyciąga z faktury terminy płatności, znacznik zapłaty i rachunki bankowe."""
    if isinstance(xml, str):
        xml = xml.encode("utf-8")
    # Faktury z KSeF to zwykły XML bez DTD; ElementTree nie rozwija encji zewnętrznych.
    root = ET.fromstring(xml)
    info = PaymentInfo()

    podmiot1 = _child(root, "Podmiot1")
    info.seller_name = _text(_child(podmiot1, "DaneIdentyfikacyjne"), "Nazwa")

    fa = _child(root, "Fa")
    platnosc = _child(fa, "Platnosc")
    if platnosc is None:
        return info

    if _text(platnosc, "Zaplacono") == "1":
        info.paid = True
        info.paid_date = _parse_date(_text(platnosc, "DataZaplaty"))

    znacznik = _text(platnosc, "ZnacznikZaplatyCzesciowej")
    if znacznik == "2":
        info.paid = True
    elif znacznik == "1":
        info.partially_paid = True

    descriptions: list[str] = []
    for termin in _children(platnosc, "TerminPlatnosci"):
        due = _parse_date(_text(termin, "Termin"))
        if due:
            info.due_dates.append(due)
        opis = _child(termin, "TerminOpis")
        if opis is not None:
            ilosc = _text(opis, "Ilosc")
            jednostka = _text(opis, "Jednostka")
            zdarzenie = _text(opis, "ZdarzeniePoczatkowe")
            parts = [p for p in (ilosc, jednostka, zdarzenie) if p]
            if parts:
                descriptions.append(" ".join(parts))
    if descriptions and not info.due_dates:
        info.due_description = "; ".join(descriptions)

    for rachunek in _children(platnosc, "RachunekBankowy"):
        nr = _text(rachunek, "NrRB")
        if nr:
            info.bank_accounts.append(nr)

    return info

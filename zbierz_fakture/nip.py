"""Walidacja numeru NIP."""

from __future__ import annotations

import re

_WEIGHTS = (6, 5, 7, 2, 3, 4, 5, 6, 7)


def normalize_nip(value: str) -> str:
    """Usuwa myślniki, spacje i prefiks PL."""
    digits = re.sub(r"[\s-]", "", value or "").upper()
    if digits.startswith("PL"):
        digits = digits[2:]
    return digits


def is_valid_nip(value: str) -> bool:
    nip = normalize_nip(value)
    if not re.fullmatch(r"\d{10}", nip):
        return False
    checksum = sum(int(d) * w for d, w in zip(nip, _WEIGHTS)) % 11
    return checksum != 10 and checksum == int(nip[9])


def format_nip(value: str) -> str:
    nip = normalize_nip(value)
    if len(nip) != 10:
        return nip
    return f"{nip[0:3]}-{nip[3:6]}-{nip[6:8]}-{nip[8:10]}"

from zbierz_fakture.nip import format_nip, is_valid_nip, normalize_nip


def test_poprawny_nip():
    assert is_valid_nip("526-025-02-74")
    assert is_valid_nip("PL 5260250274")


def test_bledny_nip():
    assert not is_valid_nip("5260250275")
    assert not is_valid_nip("123")
    assert not is_valid_nip("")


def test_format():
    assert normalize_nip("526-025-02-74") == "5260250274"
    assert format_nip("5260250274") == "526-025-02-74"

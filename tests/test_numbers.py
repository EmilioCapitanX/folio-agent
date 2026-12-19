import random

import pytest

from folio.numbers import LOCALES, format_money, format_number, parse_number


@pytest.mark.parametrize("locale,expected", [
    ("en_US", "1,234.56"), ("es_MX", "1,234.56"), ("es_ES", "1.234,56"), ("fr_FR", "1\u202f234,56"),
])
def test_format_number_conventions(locale, expected):
    assert format_number(1234.56, 2, locale) == expected


def test_dollar_sign_is_ambiguous_by_design():
    assert format_money(10, "MXN", "es_MX") == "$10.00"
    assert format_money(10, "USD", "en_US") == "$10.00"


@pytest.mark.parametrize("locale", list(LOCALES))
def test_roundtrip_money_and_quantities(locale):
    rng = random.Random(1)
    for _ in range(300):
        v = round(rng.uniform(0, 2_000_000), 2)
        for cur in ("USD", "EUR", "MXN"):
            assert parse_number(format_money(v, cur, locale), locale) == pytest.approx(v)
        dec = rng.choice([0, 2, 4, 6, 8])
        q = round(rng.uniform(0, 90000), dec)
        assert parse_number(format_number(q, dec, locale), locale) == pytest.approx(q)


def test_negative_and_garbage():
    assert parse_number("-$1,234.50", "en_US") == -1234.5
    assert parse_number("-1.234,50 €", "es_ES") == -1234.5
    with pytest.raises(ValueError):
        parse_number("••••••", "en_US")


def test_wrong_locale_changes_the_value():
    # the exact trap a screenshot extractor can fall into
    assert parse_number("1.234,56", "es_ES") == 1234.56
    with pytest.raises(ValueError):
        parse_number("1.234,56", "en_US")

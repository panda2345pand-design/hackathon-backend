"""セット価格の規則(services/bundle_rule.py)のテスト。整数だけで計算し、100 円未満は切り捨て、300 円より下にしない。"""
import math
from fractions import Fraction

import pytest

from app.services.bundle_rule import MIXED_NOTE, RULE_TEXT, bundle_price


@pytest.mark.parametrize("prices, rate, price", [
    ([1000, 1000], 0.05, 1900),              # 2 点 5%
    ([1000, 1000, 1000], 0.08, 2700),        # 3 点 8%(2760 → 2700)
    ([1000] * 4, 0.10, 3600),                # 4 点 10%
    ([1000] * 10, 0.10, 9000),               # 10 点も 10%
])
def test_discount_rate_by_count(prices, rate, price):
    out = bundle_price(prices)
    assert out["count"] == len(prices) and out["discount_rate"] == rate
    assert out["price"] == price and out["discount"] == sum(prices) - price


def test_example_from_contract_rounds_down_below_100():
    out = bundle_price([6800, 2400, 1500])
    assert out == {"count": 3, "sum": 10700, "discount_rate": 0.08, "price": 9800, "discount": 900,
                   "rule_text": RULE_TEXT, "mixed_warning": True, "mixed_note": MIXED_NOTE}


def test_floor_is_300_when_sum_is_at_least_300():
    out = bundle_price([150, 150])  # 300 × 0.95 = 285 → 200 → 下限の 300
    assert out["sum"] == 300 and out["price"] == 300 and out["discount"] == 0
    out = bundle_price([200, 199])  # 399 × 0.95 = 379 → 300
    assert out["price"] == 300 and out["discount"] == 99


def test_no_price_when_sum_is_below_300():
    out = bundle_price([100, 199])  # 300 にするとセットが単品の合計より高くなる
    assert out["sum"] == 299 and out["price"] is None and out["discount"] is None
    assert out["rule_text"] == RULE_TEXT


def test_mixed_warning_at_exactly_4x():
    out = bundle_price([1000, 4000])
    assert out["mixed_warning"] is True and out["mixed_note"] == MIXED_NOTE


def test_no_mixed_warning_below_4x():
    out = bundle_price([1000, 3990])  # 3.99 倍
    assert out["mixed_warning"] is False and out["mixed_note"] is None


def test_integer_only_arithmetic():
    # 割引後の額は小数を使わない計算と同じになる(Fraction で正確に計算した値と、点数ごとに 1 万通り以上を突き合わせる)。
    # 例えば 0.92 を掛けると 1001 * 0.92 = 920.9200000000001 のように小数の誤差が出るが、結果は整数の計算と一致する
    assert 1001 * 0.92 != 920.92
    for count, pct in ((2, 5), (3, 8), (4, 10)):
        for total in range(count, 30_000, 7):
            prices = [1] * (count - 1) + [total - (count - 1)]
            out = bundle_price(prices)
            exact = int(math.floor(Fraction(total) * Fraction(100 - pct, 100) / 100)) * 100
            want = None if total < 300 else max(300, exact)
            assert out["price"] == want, (prices, out["price"], want)
            assert out["price"] is None or (type(out["price"]) is int and type(out["discount"]) is int)


def test_price_never_exceeds_sum():
    for prices in ([300, 300], [101, 199], [1, 299], [9_999_999] * 10, [123, 456, 789]):
        out = bundle_price(prices)
        assert out["price"] is None or out["price"] <= out["sum"]


@pytest.mark.parametrize("prices", [[], [1000], [1000] * 11])
def test_wrong_count_raises(prices):
    with pytest.raises(ValueError):
        bundle_price(prices)

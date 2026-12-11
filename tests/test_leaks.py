"""漏れの検査の道具(tests/leaks.py)そのもののテスト。本当に漏れたら落ち、ランダムな値の中の数字では落ちない。"""
import pytest

from tests.leaks import assert_no_leak, leaks

SECRETS = {8700, 3700}


@pytest.mark.parametrize("leaked", [
    {"price": 8700}, {"result": {"final_price": 3700}}, {"events": [{"line": "上限は¥8,700でした"}]},
    {"commentary": ["8700円まで出せます"]}, {"note": "最低落札は3,700"}, {"text": "８，７００円"}, {"cap": 1},
])
def test_real_leaks_are_caught(leaked):
    assert leaks(leaked, SECRETS, keys=("cap",))
    with pytest.raises(AssertionError):
        assert_no_leak(leaked, SECRETS, keys=("cap",))


def test_random_values_are_not_leaks():
    """参加番号・UUID・時刻・URL の中の UUID に 4 桁が入っても、漏れとは見ない。値なしの秘密の項目名(null)も漏れではない。"""
    assert_no_leak({"join_code": "187001", "id": "1b2c8700-3700-4a1b-9c3d-0e1f87003700",
                    "item_id": "abc8700", "guest_token": "x8700y", "image_url": "/images/1b2c8700-3700-4a1b-9c3d-0e1f87003700",
                    "created_at": "2026-12-12T06:37:00.370012", "server_now": "2026-12-12T06:37:00.370Z",
                    "max_price": None, "price": 6200, "line": "¥6,200で決着!", "title": "カメラ 187000"},
                   SECRETS, keys=("max_price",))

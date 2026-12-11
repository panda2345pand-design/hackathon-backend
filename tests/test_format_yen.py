"""AI の文の金額の書き方を ¥5,800 の形にそろえる関数(app/services/ai.py の format_yen)のテスト。"""
from app.services import ai


def test_format_yen():
    f = ai.format_yen
    assert f("なんと開始価格３３００円からスタート！使用３か月") == "なんと開始価格¥3,300からスタート！使用3か月"
    assert f("みさき様が5,800円で競り勝ち") == "みさき様が¥5,800で競り勝ち"
    assert f("¥ 3300 と ￥３，３００") == "¥3,300 と ¥3,300"
    assert f("2時間ほど、1か所、型番70678") == "2時間ほど、1か所、型番70678"  # ¥ も円も付かない数字は触らない
    assert f("¥1,500円") == "¥1,500"
    assert f("") == ""

"""出品の審査(ai.check)が Gemini を待つのは 8 秒まで。過ぎたらキーワードの規則だけの審査で出品が進むことのテスト。"""
import time
from types import SimpleNamespace

from app.services import ai
from tests.conftest import ITEM


def test_check_gives_up_after_8_seconds():
    assert ai.CHECK_GIVE_UP_SECONDS == 8.0


def test_check_passes_its_give_up_to_gemini(monkeypatch):
    seen = []

    def fake(prompt, give_up=None):
        seen.append(give_up)
        return {"ok": True, "reason": "問題ありません"}

    monkeypatch.setattr(ai, "_ask_json", fake)
    assert ai.check("無印良品 マグ", "保温マグです", "Home")["source"] == "gemini"
    assert seen == [ai.CHECK_GIVE_UP_SECONDS]


def _slow_gemini(monkeypatch, seconds):
    def generate(prompt):
        time.sleep(seconds)
        return SimpleNamespace(text='{"ok": false, "reason": "遅れて返った判定"}')

    monkeypatch.setattr(ai, "_gemini", lambda: object())
    monkeypatch.setattr(ai, "_generate", generate)
    monkeypatch.setattr(ai, "HEDGE_AFTER_SECONDS", 0.1)
    monkeypatch.setattr(ai, "CHECK_GIVE_UP_SECONDS", 0.4)


def test_slow_check_falls_back_to_the_rules(monkeypatch):
    _slow_gemini(monkeypatch, 2.0)
    t0 = time.monotonic()
    verdict = ai.check("無印良品 マグ", "保温マグです", "Home")
    assert time.monotonic() - t0 < 1.0
    assert verdict["ok"] is True and verdict["source"] == "fallback"


def test_slow_check_does_not_hold_the_listing(client, users, monkeypatch):
    """Gemini が返らなくても、出品(POST /items)は審査の待ちを過ぎたら 201 で進む(禁止物の規則は残る)。"""
    assert client.post("/items", json=ITEM, headers=users["alice"]).status_code == 201  # 価格予測のモデルを先に読み込んでおく
    _slow_gemini(monkeypatch, 2.0)
    t0 = time.monotonic()
    r = client.post("/items", json=ITEM, headers=users["alice"])
    assert r.status_code == 201, r.text
    assert time.monotonic() - t0 < 1.5
    # 規則に当たる出品は、Gemini を待たずに止まる
    r = client.post("/items", json={**ITEM, "title": "スーパーコピー 財布"}, headers=users["alice"])
    assert r.status_code == 422 and "prohibited" in r.text, r.text



def test_fallback_reason_says_timeout_when_connected(monkeypatch):
    """最終 BE レビュー 5-10:つながっていて間に合わなかっただけなら「未接続」とは言わない。"""
    _slow_gemini(monkeypatch, 2.0)
    assert "時間内に終わりませんでした" in ai.check("無印良品 マグ", "保温マグです", "Home")["reason"]
    monkeypatch.setattr(ai, "_gemini", lambda: None)
    assert "未接続" in ai.check("無印良品 マグ", "保温マグです", "Home")["reason"]

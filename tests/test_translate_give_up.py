"""価格予測の前の英訳(ai.title_for_ml)が Gemini を待つのは 8 秒まで。過ぎたら元の商品名のまま予測に進むことのテスト。

呼ばれる道:出品(POST /items。価格予測とクラスタ付与で 2 回)・POST /ai/price・GET /items/{id}/price-estimate・AI 店員の相場。
"""
import time
from types import SimpleNamespace

from app.services import ai
from tests.conftest import ITEM

JA_ITEM = {**ITEM, "title": "無印良品 ステンレス保温マグ", "brand": None, "category": "Home"}


def test_translation_gives_up_after_8_seconds(monkeypatch):
    seen = []
    monkeypatch.setattr(ai, "_gemini", lambda: object())
    monkeypatch.setattr(ai, "_ask_json", lambda prompt, **kw: seen.append(kw) or {"title_en": "MUJI mug"})
    ai._en_cache.pop("まだ英訳していないマグ", None)
    assert ai.title_for_ml("まだ英訳していないマグ") == ("MUJI mug", True)
    assert seen == [{"give_up": ai.TRANSLATE_GIVE_UP_SECONDS}] and ai.TRANSLATE_GIVE_UP_SECONDS == 8.0


def _slow_gemini(monkeypatch, seconds=2.0):
    calls = []

    def generate(prompt):
        calls.append(prompt)
        time.sleep(seconds)
        return SimpleNamespace(text='{"title_en": "late answer", "ok": true, "reason": "遅れて返った"}')

    monkeypatch.setattr(ai, "_gemini", lambda: object())
    monkeypatch.setattr(ai, "_generate", generate)
    monkeypatch.setattr(ai, "HEDGE_AFTER_SECONDS", 5.0)  # 2 本目を出さない(数えやすくするため)
    monkeypatch.setattr(ai, "TRANSLATE_GIVE_UP_SECONDS", 0.3)
    monkeypatch.setattr(ai, "CHECK_GIVE_UP_SECONDS", 0.3)
    ai._en_cache.pop(JA_ITEM["title"], None)
    return calls


def _translations(calls):
    return [c for c in calls if isinstance(c, str) and "英語に直して" in c]


def test_slow_translation_falls_back_to_the_original_title(monkeypatch):
    _slow_gemini(monkeypatch)
    t0 = time.monotonic()
    assert ai.title_for_ml(JA_ITEM["title"]) == (JA_ITEM["title"], False)
    assert time.monotonic() - t0 < 1.0


def test_listing_waits_for_the_translation_only_once(client, users, monkeypatch):
    """出品は価格予測とクラスタ付与が続けて英訳を求める。1 回目をあきらめたら、2 回目は Gemini に聞き直さない。"""
    assert client.post("/items", json=ITEM, headers=users["alice"]).status_code == 201  # 価格予測のモデルを先に読み込む
    calls = _slow_gemini(monkeypatch)
    t0 = time.monotonic()
    r = client.post("/items", json=JA_ITEM, headers=users["alice"])
    waited = time.monotonic() - t0
    assert r.status_code == 201, r.text
    assert len(_translations(calls)) == 1
    assert waited < 1.2  # 審査 0.3 秒 + 英訳 0.3 秒(英訳を 2 回待てば 0.9 秒を超える)


def test_price_estimate_paths_do_not_wait_long(client, users, monkeypatch):
    """商品ページの目安(GET /items/{id}/price-estimate)と「AI に価格を聞く」(POST /ai/price)も、英訳を待ちすぎない。"""
    item = client.post("/items", json=JA_ITEM, headers=users["alice"]).json()  # Gemini 未接続のうちに出品しておく
    calls = _slow_gemini(monkeypatch)
    t0 = time.monotonic()
    r = client.get(f"/items/{item['id']}/price-estimate")
    assert r.status_code == 200 and time.monotonic() - t0 < 1.0
    assert not any(b.get("feature") == "商品名の英訳" for b in r.json().get("basis", []))  # 英訳していないので、英訳の理由は出さない
    assert len(_translations(calls)) == 1
    t0 = time.monotonic()
    r = client.post("/ai/price", json={k: JA_ITEM[k] for k in ("title", "category", "brand", "condition")},
                    headers=users["alice"])
    assert r.status_code == 200 and time.monotonic() - t0 < 1.0
    assert len(_translations(calls)) == 1  # 1 回あきらめた商品名は、しばらく聞き直さない


def test_failed_translation_is_retried_after_a_while(monkeypatch):
    calls = _slow_gemini(monkeypatch, seconds=0.6)
    assert ai.title_for_ml(JA_ITEM["title"]) == (JA_ITEM["title"], False)
    assert ai.title_for_ml(JA_ITEM["title"]) == (JA_ITEM["title"], False)
    assert len(_translations(calls)) == 1
    monkeypatch.setattr(ai, "TRANSLATE_RETRY_AFTER_SECONDS", 0.0)
    monkeypatch.setattr(ai, "TRANSLATE_GIVE_UP_SECONDS", 2.0)
    assert ai.title_for_ml(JA_ITEM["title"]) == ("late answer", True)  # 時間がたてば聞き直し、返れば使う
    assert len(_translations(calls)) == 2

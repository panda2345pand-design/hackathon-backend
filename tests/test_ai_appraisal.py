"""写真でまとめて査定(services/ai_appraisal.py、POST /ai/appraise-photo・POST /ai/bundle-price)のテスト。
Gemini と価格予測は差し替える(本物は呼ばない)。ここで Gemini が返す答えは、試験用に作業者が書いたもの。"""
import json

import pytest

from app.services import ai, ai_appraisal, bundle_rule, ml_gateway
from app.services.ai_appraisal import DATA_NOTE, NOTE_NO_ESTIMATE, NOTE_SINGLE

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
CATS = ["Men", "Electronics", "Books", "Other"]
CONDS = ["New", "Like new", "Good", "Fair", "Poor"]
UNAVAILABLE = {"available": False, "predicted_price": None, "low": None, "high": None, "currency": "JPY",
               "basis": [], "model": None}


def _item(title="ニコン フィルムカメラ", title_en="Nikon film camera", category="Electronics", condition="Good",
          brand="Nikon", box=(120, 80, 560, 430)):
    return {"title": title, "title_en": title_en, "category": category, "condition": condition, "brand": brand,
            "box_2d": list(box) if box is not None else None}


@pytest.fixture()
def gemini(monkeypatch):
    """Gemini を差し替える。state["answer"] を返し、受け取った contents と give_up を記録する。"""
    state = {"answer": None, "calls": []}

    def fake(contents, give_up=None):
        state["calls"].append((contents, give_up))
        return state["answer"]

    monkeypatch.setattr(ai, "_gemini", lambda: object())
    monkeypatch.setattr(ai, "_ask_json", fake)
    return state


@pytest.fixture()
def predict(monkeypatch):
    """価格予測を差し替える。商品名ごとに決めた値を返し、呼ばれた引数を記録する。"""
    state = {"prices": {}, "calls": []}

    def fake(title, category, brand, condition):
        state["calls"].append((title, category, brand, condition))
        price = state["prices"].get(title, 1000)
        if price is None:
            return dict(UNAVAILABLE)
        return {"available": True, "predicted_price": price, "low": price // 2, "high": price * 2, "currency": "JPY",
                "basis": [], "model": {}}

    monkeypatch.setattr(ml_gateway, "predict_price", fake)
    return state


def _run():
    return ai_appraisal.appraise(PNG, "image/png", CATS, CONDS)


def _assert_unavailable(out, reason, excluded=0):
    assert out == {"available": False, "source": "fallback", "reason": reason, "items": [], "excluded_count": excluded,
                   "bundle": None, "bundle_note": None, "data_note": DATA_NOTE}


# 1
def test_no_gemini():
    _assert_unavailable(_run(), "no_gemini")  # テストの環境ではキーが空


# 2
def test_no_answer_when_ask_json_returns_none(gemini, predict):
    gemini["answer"] = None
    _assert_unavailable(_run(), "no_answer")
    assert predict["calls"] == []  # 品も値段も作らない
    contents, give_up = gemini["calls"][0]
    assert give_up == ai_appraisal.APPRAISE_GIVE_UP_SECONDS == 15.0
    assert len(contents) == 2 and isinstance(contents[1], str)  # 写真 1 枚を 1 つの Part で渡す
    assert "値段・相場・価値は書かない" in contents[1] and "Electronics" in contents[1] and "Like new" in contents[1]


# 3
@pytest.mark.parametrize("answer", [{"items": "カメラ"}, {"items": {"title": "カメラ"}}, {"things": []}, ["カメラ"], "x"])
def test_no_answer_when_shape_is_wrong(gemini, predict, answer):
    gemini["answer"] = answer
    _assert_unavailable(_run(), "no_answer")


# 4
@pytest.mark.parametrize("items", [[], [{"title": ""}, {"title": "   "}, {"title_en": "camera"}, "カメラ", None]])
def test_no_items(gemini, predict, items):
    gemini["answer"] = {"items": items}
    _assert_unavailable(_run(), "no_items")


# 5
def test_category_and_condition_outside_choices_become_none(gemini, predict):
    gemini["answer"] = {"items": [_item(category="家電", condition="Excellent"),
                                  _item(title="本", title_en="book", category=["Books"], condition=3, brand=5)]}
    out = _run()
    a, b = out["items"]
    assert (a["category"], a["condition"], a["brand"]) == (None, None, "Nikon")
    assert (b["category"], b["condition"], b["brand"]) == (None, None, None)
    assert predict["calls"] == [("Nikon film camera", "", "Nikon", "")]  # None のときは空文字で予測に渡す
    assert b["estimate"] == UNAVAILABLE  # カテゴリもブランドも無い品は、モデルを呼ばずに目安なし


def test_text_fields_are_trimmed_and_cut(gemini, predict):
    gemini["answer"] = {"items": [_item(title="  " + "あ" * 300 + " ", title_en="a" * 300, brand="N" * 200)]}
    item = _run()["items"][0]
    assert item["title"] == "あ" * 100 and item["title_en"] == "a" * 100 and item["brand"] == "N" * 80


# 6
@pytest.mark.parametrize("box, want", [
    ([120, 80, 560, 430], [120, 80, 560, 430]),
    ([120.4, 80.6, 559.5, 430.0], [120, 81, 560, 430]),     # 整数に丸める
    ([0, 0, 1000, 1000], [0, 0, 1000, 1000]),
    ([-1, 80, 560, 430], None),                              # 範囲外
    ([120, 80, 1001, 430], None),
    ([560, 80, 120, 430], None),                             # 逆転
    ([120, 430, 560, 80], None),
    ([100, 100, 100, 500], None),                            # 高さ 0
    ([100, 100, 150, 190], None),                            # 50×90 = 4500 < 5000(全体の 0.5%)
    ([100, 100, 150, 200], [100, 100, 150, 200]),            # 50×100 = 5000 ちょうどは通す
    ([120, 80, 560], None),                                  # 長さ違い
    ([120, 80, 560, 430, 5], None),
    (["120", 80, 560, 430], None),                           # 数でない
    ([True, 80, 560, 430], None),
    ({"ymin": 1}, None),
    (None, None),
])
def test_box_validation(gemini, predict, box, want):
    raw = _item()
    raw["box_2d"] = box
    gemini["answer"] = {"items": [raw]}
    assert _run()["items"][0]["box"] == want


# 7
def test_at_most_six_items(gemini, predict):
    gemini["answer"] = {"items": [_item(title=f"品{i}", title_en=f"item {i}") for i in range(1, 8)]}
    out = _run()
    assert [it["index"] for it in out["items"]] == [1, 2, 3, 4, 5, 6]
    assert [it["title"] for it in out["items"]] == [f"品{i}" for i in range(1, 7)]
    assert len(predict["calls"]) == 6


# 8
def test_prohibited_items_are_excluded(gemini, predict):
    gemini["answer"] = {"items": [_item(), _item(title="電子タバコ", title_en="vape pen"),
                                  _item(title="文庫本", title_en="paperback book")]}
    out = _run()
    assert out["available"] is True and out["excluded_count"] == 1
    assert [it["title"] for it in out["items"]] == ["ニコン フィルムカメラ", "文庫本"]
    assert [it["index"] for it in out["items"]] == [1, 2]  # 外したあとで番号を振り直す


def test_all_prohibited_is_no_items(gemini, predict):
    gemini["answer"] = {"items": [_item(title="電子タバコ", title_en="vape"), _item(title="Rolex レプリカ", title_en="replica watch")]}
    _assert_unavailable(_run(), "no_items", excluded=2)
    assert predict["calls"] == []


# 9:本物の predict_price を通しても、英語名があれば翻訳(Gemini)は呼ばれない
class _FakePredictor:
    def __init__(self):
        self.titles = []

    def predict_price(self, title, category, brand, condition):
        self.titles.append(title)
        return {"available": True, "predicted_price": 6800, "low": 4500, "high": 9000, "currency": "JPY",
                "basis": [], "model": {}}


def test_title_en_goes_to_model_without_translation(gemini, monkeypatch):
    fake = _FakePredictor()
    monkeypatch.setattr(ml_gateway, "_predictor", lambda: fake)
    gemini["answer"] = {"items": [_item(), _item(title="文庫本", title_en="paperback book", category=None, condition=None)]}
    out = _run()
    assert fake.titles == ["Nikon film camera", "paperback book"]
    assert len(gemini["calls"]) == 1  # Gemini は査定の 1 回だけ(title_for_ml の翻訳は走らない)
    assert all(it["estimate"]["available"] for it in out["items"])


# 10
def test_japanese_title_en_gets_no_estimate_and_no_translation(gemini, predict):
    gemini["answer"] = {"items": [_item(title="文庫本", title_en="文庫本"), _item(title="マグ", title_en=None),
                                  _item(title="文庫本", title_en="文庫本 paperback")]}
    out = _run()
    a, b, c = out["items"]
    assert a["title_en"] is None and b["title_en"] is None and c["title_en"] == "paperback"
    assert a["estimate"] == UNAVAILABLE and b["estimate"] == UNAVAILABLE  # 日本語名を予測に渡さない(渡すと翻訳が走る)
    assert [call[0] for call in predict["calls"]] == ["paperback"]
    assert len(gemini["calls"]) == 1
    assert out["bundle"] is None and out["bundle_note"] == NOTE_NO_ESTIMATE


@pytest.mark.parametrize("raw, want", [
    ("Pokémon cards", "Pokemon cards"),
    ("Hermès scarf", "Hermes scarf"),
    ("“The Book” – 2nd ed.", '"The Book" - 2nd ed.'),
    ("ＳＯＮＹ　Walkman", "SONY Walkman"),   # 全角の英数字・空白
    ("ポケモン", None),
    ("…", None),
])
def test_title_en_is_folded_to_ascii(gemini, predict, raw, want):
    gemini["answer"] = {"items": [_item(title_en=raw)]}
    item = _run()["items"][0]
    assert item["title_en"] == want
    if want:
        assert predict["calls"][0][0] == want and want.isascii()
    else:
        assert predict["calls"] == [] and item["estimate"] == UNAVAILABLE


# 目安を出すには、英語名に加えてカテゴリかブランドが要る(名前だけの品に、全体の基準値のような目安を出さない)
@pytest.mark.parametrize("category, brand, available", [
    ("Electronics", "Nikon", True), ("Electronics", None, True), (None, "Nikon", True), (None, None, False)])
def test_estimate_needs_category_or_brand(gemini, predict, category, brand, available):
    gemini["answer"] = {"items": [_item(title="なにか", title_en="thing", category=category, brand=brand),
                                  _item(title="文庫本", title_en="paperback book", category="Books", brand=None)]}
    out = _run()
    first = out["items"][0]
    assert first["estimate"]["available"] is available and len(predict["calls"]) == (2 if available else 1)
    if available:
        assert out["bundle"] is not None and out["bundle_note"] is None
    else:  # 目安の無い品はセットの計算に入れない
        assert first["estimate"] == UNAVAILABLE and out["bundle"] is None and out["bundle_note"] == NOTE_NO_ESTIMATE


# 商品名に値段が書かれていたら、その品は使わない/ブランドに値段・連絡先があれば null
@pytest.mark.parametrize("title, title_en", [
    ("ニコン カメラ 相場8,000円くらい", "Nikon camera"),
    ("ニコン カメラ 8000円", "Nikon camera"),
    ("ニコン カメラ 三千円", "Nikon camera"),
    ("ニコン カメラ 2万", "Nikon camera"),
    ("ニコン カメラ ¥8,000", "Nikon camera"),
    ("ニコン カメラ 定価あり", "Nikon camera"),
    ("ニコン カメラ", "Nikon camera worth $80"),
    ("ニコン カメラ", "Nikon camera $80"),
    ("ニコン カメラ", "Nikon camera 80 USD"),
    ("ニコン カメラ", "Nikon camera, price 8000 yen"),
])
def test_item_with_price_in_name_is_dropped(gemini, predict, title, title_en):
    gemini["answer"] = {"items": [_item(title=title, title_en=title_en), _item(title="文庫本", title_en="paperback book")]}
    out = _run()
    assert [it["title"] for it in out["items"]] == ["文庫本"] and out["items"][0]["index"] == 1
    assert out["excluded_count"] == 0  # 禁止物の数とは別
    assert predict["calls"] == [("paperback book", "Electronics", "Nikon", "Good")]


def test_price_in_every_name_is_no_items(gemini, predict):
    gemini["answer"] = {"items": [_item(title="カメラ 5000円"), _item(title="本", title_en="book $5")]}
    _assert_unavailable(_run(), "no_items")


@pytest.mark.parametrize("title, title_en", [
    ("円形のテーブル", "round table"), ("1600万画素 デジカメ", "16MP digital camera"),
    ("iPhone 13 ケース", "iPhone 13 case"), ("100均の収納ケース", "storage case")])
def test_names_without_price_are_kept(gemini, predict, title, title_en):
    gemini["answer"] = {"items": [_item(title=title, title_en=title_en)]}
    assert _run()["items"][0]["title"] == title


@pytest.mark.parametrize("brand", ["¥8,000", "相場 3000円", "https://example.com", "www.example.jp", "shop@example.com",
                                   "@seller", "example.com"])
def test_brand_with_price_or_link_becomes_none(gemini, predict, brand):
    gemini["answer"] = {"items": [_item(brand=brand)]}
    assert _run()["items"][0]["brand"] is None


def test_newlines_in_names_become_spaces(gemini, predict):
    gemini["answer"] = {"items": [_item(title="本\n連絡は\tこちら", title_en="paper\nback")]}
    item = _run()["items"][0]
    assert item["title"] == "本 連絡は こちら" and item["title_en"] == "paper back"


def test_prohibited_word_in_brand_is_excluded(gemini, predict):
    gemini["answer"] = {"items": [_item(title="腕時計", title_en="watch", brand="スーパーコピー"), _item()]}
    out = _run()
    assert out["excluded_count"] == 1 and [it["title"] for it in out["items"]] == ["ニコン フィルムカメラ"]


# 11
def test_estimate_unavailable_means_no_bundle(gemini, predict):
    predict["prices"] = {"Nikon film camera": 6800, "paperback book": None}
    gemini["answer"] = {"items": [_item(), _item(title="文庫本", title_en="paperback book")]}
    out = _run()
    assert out["available"] is True
    assert out["items"][1]["estimate"] == UNAVAILABLE
    assert out["bundle"] is None and out["bundle_note"] == NOTE_NO_ESTIMATE == "目安が出ない品があるため、セット価格は出していません"


def test_model_missing_still_returns_items(gemini, monkeypatch):
    monkeypatch.setattr(ml_gateway, "_predictor", lambda: None)
    gemini["answer"] = {"items": [_item(), _item(title="文庫本", title_en="paperback book")]}
    out = _run()
    assert len(out["items"]) == 2 and all(it["estimate"] == UNAVAILABLE for it in out["items"])
    assert out["bundle"] is None and out["bundle_note"] == NOTE_NO_ESTIMATE


# 12
def test_single_item_has_no_bundle(gemini, predict):
    gemini["answer"] = {"items": [_item()]}
    out = _run()
    assert out["available"] is True and len(out["items"]) == 1
    assert out["bundle"] is None and out["bundle_note"] == NOTE_SINGLE == "2点以上の品が見つかったときにセット価格を出します"


# 13
def test_three_items_bundle_follows_rule(gemini, predict):
    predict["prices"] = {"Nikon film camera": 6800, "paperback book": 2400, "mug": 1500}
    gemini["answer"] = {"items": [_item(), _item(title="文庫本", title_en="paperback book"),
                                  _item(title="マグカップ", title_en="mug", category="Other")]}
    out = _run()
    assert out["available"] is True and out["source"] == "gemini" and out["reason"] is None
    assert out["bundle"] == bundle_rule.bundle_price([6800, 2400, 1500])
    assert out["bundle"]["price"] == 9800 and out["bundle"]["discount"] == 900
    assert out["bundle_note"] is None and out["data_note"] == DATA_NOTE
    first = out["items"][0]
    assert set(first) == {"index", "title", "title_en", "category", "condition", "brand", "box", "estimate"}
    assert first["estimate"]["predicted_price"] == 6800


# 14:API
def _upload(client, who):
    r = client.post("/images", files={"file": ("photo.png", PNG, "image/png")}, headers=who)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _keys(obj) -> set[str]:
    if isinstance(obj, dict):
        return set(obj) | {k for v in obj.values() for k in _keys(v)}
    if isinstance(obj, list):
        return {k for v in obj for k in _keys(v)}
    return set()


def test_api_appraise_photo(client, users, gemini, predict):
    image_id = _upload(client, users["alice"])
    assert client.post("/ai/appraise-photo", json={"image_id": image_id}).status_code == 401
    r = client.post("/ai/appraise-photo", json={"image_id": "no-such-id"}, headers=users["alice"])
    assert r.status_code == 404 and r.json()["detail"]["code"] == "image_not_found"
    r = client.post("/ai/appraise-photo", json={"image_id": image_id, "min_price": 100}, headers=users["alice"])
    assert r.status_code == 422

    predict["prices"] = {"Nikon film camera": 6800, "paperback book": 2400, "mug": 1500}
    gemini["answer"] = {"items": [_item(), _item(title="文庫本", title_en="paperback book", box=None),
                                  _item(title="マグカップ", title_en="mug")]}
    r = client.post("/ai/appraise-photo", json={"image_id": image_id}, headers=users["alice"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["available"] is True and body["bundle"]["price"] == 9800 and body["items"][1]["box"] is None
    assert gemini["calls"][0][0][0].inline_data.data == PNG  # 保存した写真そのものを Gemini に渡す
    assert "min_price" not in _keys(body)


def test_api_appraise_photo_without_gemini(client, users):
    image_id = _upload(client, users["alice"])
    r = client.post("/ai/appraise-photo", json={"image_id": image_id}, headers=users["alice"])
    assert r.status_code == 200
    body = r.json()
    assert body["available"] is False and body["reason"] == "no_gemini" and body["items"] == []
    assert "min_price" not in _keys(body)


def test_api_bundle_price(client, users):
    assert client.post("/ai/bundle-price", json={"prices": [6800, 2400, 1500]}).status_code == 401
    r = client.post("/ai/bundle-price", json={"prices": [6800, 2400, 1500]}, headers=users["alice"])
    assert r.status_code == 200 and r.json() == bundle_rule.bundle_price([6800, 2400, 1500])
    assert r.json()["price"] == 9800 and "min_price" not in _keys(r.json())
    for bad in ({"prices": [1000]}, {"prices": [1000] * 11}, {"prices": ["5000", 1000]}, {"prices": [5000.0, 1000]},
                {"prices": [0, 1000]}, {"prices": [10_000_000, 1000]}, {"prices": [1000, 1000], "min_price": 1},
                {"prices": [True, 1000]}, {}):
        r = client.post("/ai/bundle-price", json=bad, headers=users["alice"])
        assert r.status_code == 422, bad


# 待ち時間:査定の中では翻訳(1 本 28 秒まで)を呼ばないので、全体は 15 秒の枠に収まる。
# _ask_json は本物を使い、Gemini を呼ぶ所(_generate)だけを差し替える。写真の問い合わせはすぐ返り、
# 文字だけの問い合わせ(= 翻訳)は、テストが終わるまで返らない
@pytest.fixture()
def slow_text_gemini(monkeypatch):
    import threading
    from types import SimpleNamespace

    release, calls = threading.Event(), []
    state = {"answer": None, "vision_blocks": False}

    def fake_generate(prompt):
        kind = "vision" if isinstance(prompt, list) else "text"
        calls.append(kind)
        if kind == "text" or state["vision_blocks"]:
            release.wait(60)
            return SimpleNamespace(text="{}")
        return SimpleNamespace(text=json.dumps(state["answer"]))

    monkeypatch.setattr(ai, "_gemini", lambda: object())
    monkeypatch.setattr(ai, "_generate", fake_generate)
    monkeypatch.setattr(ml_gateway, "_predictor", lambda: _FakePredictor())
    ai._en_cache.clear()
    yield state, calls
    release.set()


def test_whole_appraisal_stays_within_15_seconds_without_translation(slow_text_gemini):
    import time
    state, calls = slow_text_gemini
    state["answer"] = {"items": [
        _item(title="ポケモンカード", title_en="Pokémon cards", category="Other", brand=None),
        _item(title="エルメス スカーフ", title_en="Hermès scarf", category=None, brand="Hermès"),
        _item(title="本", title_en="“The Book” – 2nd ed.", category="Books", brand=None),
        _item(title="文庫本", title_en="文庫本", category="Books", brand=None),
        _item(title="マグカップ", title_en=None, category="Other", brand=None),
        _item(title="ニコン フィルムカメラ"),
    ]}
    t0 = time.monotonic()
    out = _run()
    elapsed = time.monotonic() - t0
    assert elapsed < 3, elapsed  # 翻訳に回れば、品ごとに最大 28 秒待つ
    assert calls == ["vision"]  # Gemini は写真の 1 本だけ
    assert [it["title_en"] for it in out["items"]] == ["Pokemon cards", "Hermes scarf", '"The Book" - 2nd ed.', None, None,
                                                     "Nikon film camera"]
    assert [it["estimate"]["available"] for it in out["items"]] == [True, True, True, False, False, True]


def test_slow_photo_answer_gives_up_at_the_limit(slow_text_gemini, monkeypatch):
    import time
    state, calls = slow_text_gemini
    state["vision_blocks"] = True
    monkeypatch.setattr(ai_appraisal, "APPRAISE_GIVE_UP_SECONDS", 0.5)  # 本番は 15 秒。テストを速くするため縮める
    t0 = time.monotonic()
    out = _run()
    assert time.monotonic() - t0 < 2
    _assert_unavailable(out, "no_answer")

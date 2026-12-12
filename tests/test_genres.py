"""ジャンル特集と期間限定の特集。"""
from datetime import date, datetime
from types import SimpleNamespace

from app.services import genres as G
from tests.conftest import auth


def test_classify_uses_title_then_description_then_category():
    cls = G.classify("Pink bunny plush", "かわいいぬいぐるみです", "Toys & Collectibles")
    assert cls["kawaii"] == {"source": "title", "word": "pink"}
    assert cls["oshi"] == {"source": "category", "word": "Toys & Collectibles"}
    cls = G.classify("Teapot", "昭和の陶器の急須", "Home")
    assert cls["retro"] == {"source": "description", "word": "昭和"}
    assert cls["wa"]["word"] in ("teapot", "陶器")


def test_english_words_match_whole_words_only():
    assert "kawaii" not in G.classify("Elbow pad", "", "Sports & outdoors")  # bow は elbow に当たらない
    assert G.classify("Levi's 501 denim", "", "Men")["furugi"]["source"] == "title"


def test_ten_genres():
    assert len(G.GENRES) == 10 and len(set(G.GENRE_SLUGS)) == 10


def test_seasons_only_in_their_period():
    ids = {f["id"] for f in G.active_seasons(date(2026, 12, 12))}
    assert {"season-osouji", "season-winter-gift"} <= ids and "season-summer-fes" not in ids
    assert {f["id"] for f in G.active_seasons(date(2026, 12, 28))} == {"season-osouji"}
    assert G.active_seasons(date(2026, 1, 20)) == []
    f = next(f for f in G.active_seasons(date(2026, 12, 12)) if f["id"] == "season-osouji")
    assert (f["starts_on"], f["ends_on"]) == ("2026-12-01", "2026-12-31")


def test_trend_parse_and_sources():
    text = '```json\n{"trends": [{"title": "フィルムカメラ", "lead": "若い人に人気", "words": ["film camera", "フィルムカメラ"]}, {"title": "", "words": []}]}\n```'
    assert G._parse_trends(text) == [{"title": "フィルムカメラ", "lead": "若い人に人気", "words": ["film camera", "フィルムカメラ"]}]
    assert G._parse_trends("no json") == []
    web = SimpleNamespace(uri="https://example.com/a", title="例")
    r = SimpleNamespace(candidates=[SimpleNamespace(grounding_metadata=SimpleNamespace(grounding_chunks=[SimpleNamespace(web=web)] * 2))])
    assert G._sources(r) == [{"title": "例", "uri": "https://example.com/a"}]


def test_trend_without_gemini_is_unavailable():
    assert G.trend_features() == ([], "unavailable")


def test_trend_expires_after_its_period(monkeypatch):
    from app.services import ai
    monkeypatch.setattr(ai, "_configured", lambda: True)
    now = datetime(2026, 12, 12, 10, tzinfo=G.JST)
    feature = {"id": "trend-1", "kind": "trend", "title": "t", "lead": "", "starts_on": "2026-12-12", "ends_on": "2026-12-19",
               "words": ["x"], "basis": "", "sources": [{"title": "s", "uri": "https://e"}], "researched_at": ""}
    monkeypatch.setitem(G._trend, "features", [feature])
    monkeypatch.setitem(G._trend, "at", now)
    monkeypatch.setitem(G._trend, "running", False)
    assert G.trend_features(now) == ([feature], "ready")
    later = datetime(2026, 12, 20, 0, 30, tzinfo=G.JST)
    monkeypatch.setattr(G, "_refresh_job", lambda: G._trend.update(running=False))
    assert G.trend_features(later)[0] == []


def test_genres_api(client, users):
    for title, desc, cat in (("Pink ribbon bag", "かわいい", "Women"), ("Sony headphones", "動作確認済み", "Electronics"),
                             ("Storage basket", "大掃除で出てきました", "Home")):
        r = client.post("/items", json={"title": title, "description": desc, "category": cat, "brand": None,
                                        "condition": "Good", "price": 3000}, headers=users["alice"])
        assert r.status_code == 201, r.text
    body = client.get("/genres").json()
    counts = {g["slug"]: g["count"] for g in body["genres"]}
    assert counts["kawaii"] == 1 and counts["gadget"] == 1 and len(counts) == 10
    assert body["trend_status"] == "unavailable"  # テストでは Gemini 未接続
    items = client.get("/genres/kawaii/items").json()
    assert items["total"] == 1 and items["items"][0]["genre_reason"] == {"source": "title", "word": "pink"}
    assert client.get("/genres/nope/items").status_code == 404
    osouji = next((f for f in body["limited"] if f["id"] == "season-osouji"), None)
    if osouji:  # 12月のときだけ
        r = client.get("/features/season-osouji/items").json()
        assert r["total"] >= 1 and r["feature"]["ends_on"].endswith("-12-31")
    assert client.get("/features/season-nope/items").status_code == 404


def test_trend_lasts_seven_days_including_today(monkeypatch):
    """調べた日をふくめて 7 日(12/12 に調べたら 12/18 まで)。Gemini の応答は作り物に差し替える。"""
    from app.services import ai
    web = SimpleNamespace(uri="https://example.com/a", title="例")
    resp = SimpleNamespace(text='{"trends": [{"title": "t", "lead": "l", "words": ["x"]}]}',
                           candidates=[SimpleNamespace(grounding_metadata=SimpleNamespace(grounding_chunks=[SimpleNamespace(web=web)],
                                                                                         web_search_queries=["q"]))])
    client = SimpleNamespace(models=SimpleNamespace(generate_content=lambda **kw: resp))
    monkeypatch.setattr(ai, "_gemini", lambda: client)
    f = G.research_trends(datetime(2026, 12, 12, 10, tzinfo=G.JST))
    assert (f[0]["starts_on"], f[0]["ends_on"]) == ("2026-12-12", "2026-12-18") and f[0]["queries"] == ["q"]

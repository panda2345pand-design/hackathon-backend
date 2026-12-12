"""ジャンル特集と期間限定の特集。"""
from datetime import date, datetime
from types import SimpleNamespace

from app.services import genres as G
from tests.conftest import auth


def test_classify_uses_title_then_description():
    cls = G.classify("Pink bunny plush", "かわいいぬいぐるみです", "Toys & Collectibles")
    assert cls["kawaii"] == {"source": "title", "word": "plush"}  # 強い言葉が先
    cls = G.classify("Teapot", "昭和の陶器の急須", "Home")
    assert cls["retro"] == {"source": "description", "word": "昭和"}
    assert cls["wa"]["word"] == "teapot"


def test_english_words_match_whole_words_only():
    assert "kawaii" not in G.classify("Elbow pad", "", "Women")  # bow は elbow に当たらない
    assert G.classify("Levi's 501 denim", "", "Men")["furugi"]["source"] == "title"


# 2026-12-12 にふうたが見つけた外れ(と、上から 20 件を見て見つけた外れ)。色・お菓子・形の言葉は、カテゴリと組み合わせたときだけ効かせる
MISSES = [
    ("PINK LUGGAGE", "", "Other", "kawaii"),  # 色の名前だけ(旅行かばん)
    ("Pink Princess Philodendron", "", "Garden & Outdoor", "kawaii"),  # 観葉植物の品種名
    ("Vintage Cut-Glass Candy Dish", "", "Vintage & collectibles", "kawaii"),  # お菓子の言葉だけ(食器)
    ("victoria secret black and gold cute luggage", "", "Other", "kawaii"),
    ("Miley Cyrus Plastic Hearts Vinyl", "", "Handmade", "kawaii"),  # アルバムの名前
    ("Primitive Complete Skateboard 8.0", "Primitiveの「Primitive Complete Skateboard 8.0」。カテゴリ:スポーツ・アウトドア。状態:新品。",
     "Sports & outdoors", "outdoor"),  # 説明の「カテゴリ:…アウトドア」から当たっていた
    ("David Cassidy autograph photo 8 x 10", "「David Cassidy autograph photo 8 x 10」。カテゴリ:ヴィンテージ・収集品。状態:良い。",
     "Vintage & collectibles", "furugi"),  # 説明のカテゴリ名「ヴィンテージ」から当たっていた
    ("Kickee ski footie", "", "Kids", "outdoor"),  # 赤ちゃんの服の名前
    ("Size 9 - Jordan 1 Retro High OG University Blue", "", "Men", "retro"),  # スニーカーの型名
    ("Size 9 - Jordan 1 Retro High OG University Blue", "", "Men", "furugi"),
    ("Disney's Mickey Mouse 4 patch set", "", "Vintage & collectibles", "gadget"),  # mouse = ミッキーマウス
    ("Minnie Mouse sandals", "", "Women", "gadget"),
    ("Audrey Hepburn dvds", "", "Electronics", "gadget"),  # 家電のカテゴリというだけ
    ("Yu-Gi-Oh! Dark Paladin japanese Beckett graded 4", "", "Toys & Collectibles", "wa"),  # 日本語版のカード
    ("Ju-Ju-Be highlighter yellow bff", "", "Kids", "study"),  # 色の名前(かばん)
    ("Suicide Squad King Shark TPB. DC Comics", "", "Books", "study"),  # 本のカテゴリというだけ
    ("HP 61XL Tri-Color & Black Ink Cartridges", "", "Office", "study"),
    ("KitchenAid 5-Quart Ceramic Bowl in Confetti Sprinkle", "", "Home", "minimal"),
    ("小鉢 5 枚セット", "白い陶器の小鉢です。", "Home", "wa"),  # 「陶器」だけでは和ものと言えない(Codex の指摘)
    ("Monstera Albo", "", "Garden & Outdoor", "outdoor"),  # 観葉植物(ガーデンのカテゴリというだけ)
]

HITS = [
    ("Zara Pink Faux Leather Pleated Mini Skirt", "", "Women", "kawaii", "pink"),  # 服のピンクは入れる
    ("Squishmallows Horace the Yeti 12\" Stuffed Plush", "", "Toys & Collectibles", "kawaii", "plush"),
    ("Hello Kitty PASSPORT COVER travel holder", "", "Other", "kawaii", "hello kitty"),  # 強い言葉はカテゴリを問わない
    ("Vintage Cut-Glass Candy Dish", "", "Vintage & collectibles", "retro", "vintage"),
    ("Pyrex mushroom mixing bowl #402", "", "Vintage & collectibles", "retro", "pyrex"),
    ("Original Head Hammock - Blue Beach Camping", "", "Garden & Outdoor", "outdoor", "camping"),
    ("Chopper Ltd marvel hulk 125 snowboard", "", "Sports & outdoors", "outdoor", "snowboard"),
    ("Ps4 controller", "", "Electronics", "gadget", "ps4"),
    ("Veterinary Histology Textbook bundle", "", "Books", "study", "textbook"),
    ("vintage Harris Tweed jacket pure Scottish wool", "", "Women", "furugi", "harris tweed"),
    ("Smiski Museum Series: Fujin & Raijin", "", "Toys & Collectibles", "wa", "fujin"),
    ("Yeti Rambler 12 oz slim white", "", "Home", "minimal", "white"),
    ("Air Jordan 1 Mid SE Canvas Paint Splatter", "", "Men", "street", "jordan"),
    ("ateez wooyoung jongho pob photocard", "", "Toys & Collectibles", "oshi", "photocard"),
]


def test_misses_are_not_in_the_genre():
    for title, desc, cat, slug in MISSES:
        assert slug not in G.classify(title, desc, cat), (title, slug)


def test_hits_stay_in_the_genre():
    for title, desc, cat, slug, word in HITS:
        assert G.classify(title, desc, cat).get(slug) == {"source": "title", "word": word}, (title, slug)


def test_every_genre_has_items_in_the_sample_data():
    """見本データ(seed)で、どのジャンルも空にならない(言葉を弱めすぎていない)。"""
    import json
    from pathlib import Path
    rows = json.loads((Path(__file__).resolve().parents[1] / "seed" / "seed_items.json").read_text(encoding="utf-8"))
    counts = {slug: 0 for slug in G.GENRE_SLUGS}
    for r in rows:
        for slug in G.classify(r["title"], r.get("description"), r.get("category")):
            counts[slug] += 1
    assert all(n > 0 for n in counts.values()), counts


def test_ten_genres():
    assert len(G.GENRES) == 10 and len(set(G.GENRE_SLUGS)) == 10


def test_seasons_only_in_their_period():
    ids = {f["id"] for f in G.active_seasons(date(2026, 12, 12))}
    assert {"season-osouji", "season-winter-gift"} <= ids and "season-summer-fes" not in ids
    assert {f["id"] for f in G.active_seasons(date(2026, 12, 28))} == {"season-osouji"}
    assert G.active_seasons(date(2026, 1, 20)) == []
    f = next(f for f in G.active_seasons(date(2026, 12, 12)) if f["id"] == "season-osouji")
    assert (f["starts_on"], f["ends_on"]) == ("2026-12-01", "2026-12-31")


TREND_TEXT = """【1】名前: フィルムカメラ
説明: 若い人のあいだで写ルンですの再販が話題です。
言葉: film camera、フィルムカメラ、写ルンです
【2】名前: 書道具
説明: 書道がユネスコの無形文化遺産に決まりました。
言葉: 硯、筆、calligraphy
【3】名前: 名前だけ
説明:
言葉:
"""


def _byte(text, seg, nth=0):
    """seg が text の中で nth 番目に出てくる位置(バイト)。Gemini の segment.start_index と同じ数え方"""
    pos = -1
    for _ in range(nth + 1):
        pos = text.find(seg, pos + 1)
    return len(text[:pos].encode("utf-8")) if pos >= 0 else None


def _resp(text, chunks, supports, queries=("2026年12月 トレンド",)):
    meta = SimpleNamespace(
        grounding_chunks=[SimpleNamespace(web=SimpleNamespace(uri=u, title=t, domain=t)) for t, u in chunks],
        grounding_supports=[SimpleNamespace(segment=SimpleNamespace(text=seg, start_index=_byte(text, seg, sp[2] if len(sp) > 2 else 0)),
                                            grounding_chunk_indices=sp[1]) for sp in supports for seg in [sp[0]]],
        web_search_queries=list(queries),
        search_entry_point=SimpleNamespace(rendered_content="<div>chips</div>"))
    return SimpleNamespace(text=text, candidates=[SimpleNamespace(grounding_metadata=meta)])


def test_trend_parse():
    t = G._parse_trends(TREND_TEXT)
    assert [x["title"] for x in t] == ["フィルムカメラ", "書道具"]  # 言葉が無いものは捨てる
    assert t[0]["words"] == ["film camera", "フィルムカメラ", "写ルンです"] and t[1]["lead"].startswith("書道が")
    assert G._parse_trends("ふつうの文章") == []


def test_trend_sources_are_attached_per_trend_and_unsourced_lead_is_dropped():
    """出典は、その流行の説明の文を支えるものだけを付ける。出典が1つも無い流行は、説明の文(事実の言い切り)を出さない。"""
    r = _resp(TREND_TEXT, [("example.com", "https://example.com/a"), ("news.example", "https://news.example/b")],
              [("若い人のあいだで写ルンですの再販が話題です。", [0, 1])])
    trends = G._parse_trends(r.text)
    G._attach_sources(trends, G._chunks(r), G._supports(r))
    assert [s["uri"] for s in trends[0]["sources"]] == ["https://example.com/a", "https://news.example/b"]
    assert trends[0]["lead"].startswith("若い人")
    assert trends[1]["sources"] == [] and trends[1]["lead"] == ""
    assert G._search_entry_html(r) == "<div>chips</div>"


def test_partial_segment_and_other_trends_supports_do_not_back_a_sentence():
    """segment が文の一部しか覆っていないときと、別の流行の文の出典は、根拠にしない(Codex の指摘)。"""
    text = ("【1】名前: A\n説明: Aが発売された。\n言葉: a、エー\n"
            "【2】名前: B\n説明: Bが1位になり、フリマでも高値で売れている。\n言葉: b、ビー\n")
    r = _resp(text, [("a.example", "https://a.example/1"), ("b.example", "https://b.example/1")],
              [("説明: Aが発売された", [0]), ("Bが1位になり", [1])])
    trends = G._parse_trends(r.text)
    G._attach_sources(trends, G._chunks(r), G._supports(r))
    assert trends[0]["lead"] == "Aが発売された。" and [s["uri"] for s in trends[0]["sources"]] == ["https://a.example/1"]
    assert trends[1]["lead"] == "" and trends[1]["sources"] == []
    # 同じ文が2つの流行に出てきても、出典は segment の位置にある流行にだけ付ける
    text2 = "【1】名前: A\n説明: Aが発売された。\n言葉: a\n【2】名前: B\n説明: Aが発売された。\n言葉: b\n"
    r2 = _resp(text2, [("a.example", "https://a.example/1")], [("説明: Aが発売された", [0], 0)])
    t2 = G._parse_trends(r2.text)
    G._attach_sources(t2, G._chunks(r2), G._supports(r2))
    assert t2[0]["sources"] and t2[0]["lead"] == "Aが発売された。"
    assert t2[1]["sources"] == [] and t2[1]["lead"] == ""


def test_only_supported_sentences_stay_in_the_lead():
    text = "【1】名前: ロングブーツ\n説明: ランキングで1位になりました。フリマでも需要が高まっています。\n言葉: boots、ブーツ\n"
    r = _resp(text, [("trilltrill.jp", "https://t.example/1")], [("ランキングで1位になりました。", [0])])
    trends = G._parse_trends(r.text)
    G._attach_sources(trends, G._chunks(r), G._supports(r))
    assert trends[0]["lead"] == "ランキングで1位になりました。"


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
    for title, desc, cat in (("Pink ribbon bag", "通学に使っていました", "Women"), ("Sony headphones", "動作確認済み", "Electronics"),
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
    resp = _resp(TREND_TEXT, [], [], queries=["q"])
    seen = {}
    client = SimpleNamespace(models=SimpleNamespace(generate_content=lambda **kw: seen.update(kw) or resp))
    monkeypatch.setattr(ai, "_gemini", lambda: client)
    f = G.research_trends(datetime(2026, 12, 12, 10, tzinfo=G.JST))
    assert (f[0]["starts_on"], f[0]["ends_on"]) == ("2026-12-12", "2026-12-18") and f[0]["queries"] == ["q"]
    assert "2026年12月12日" in seen["contents"] and "2026年12月" in seen["contents"]  # 今日の日付を渡す
    assert all(x["lead"] == "" and x["sources"] == [] for x in f)  # 出典が無い回は説明の文を出さない


def test_trend_without_search_is_not_published(monkeypatch):
    from app.services import ai
    resp = _resp(TREND_TEXT, [], [], queries=[])
    monkeypatch.setattr(ai, "_gemini", lambda: SimpleNamespace(models=SimpleNamespace(generate_content=lambda **kw: resp)))
    assert G.research_trends(datetime(2026, 12, 12, 10, tzinfo=G.JST)) == []

"""AI ライブ競りのせりふ(app/services/auction_ai.py)のテスト。Gemini の返事を差し替えて、受け取る・捨てるの判定を確かめる。"""
from app.services import auction_ai, auction_rule as R


def _result():
    bids = [R.Bid("b1", "たかし", "direct", 4400, 1), R.Bid("b2", "ふうた", "osaka", 8700, 2), R.Bid("b3", "みさき", "butler", 6200, 3)]
    return R.run(bids, 3000, 3700)


def _lines(monkeypatch, answer):
    r = _result()
    monkeypatch.setattr(auction_ai, "_ask_json", lambda prompt, give_up=None: answer(prompt))
    return r, auction_ai.generate_auction_lines("カメラ", r["events"], r["outcome"], r["final_price"], r["winner_nickname"],
                                                r["winner_persona"], notes={"b1": "絶対ほしい!"})


def _speaking(r):
    return [i for i, e in enumerate(r["events"]) if e["kind"] in ("drop", "sold")]


def test_gemini_lines_are_used_when_valid(monkeypatch):
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        idx = _speaking(_result())
        return {"lines": [{"i": i, "line": f"せりふ{n}"} for n, i in enumerate(idx)], "commentary": ["6,200円で決着!", "おめでとう!"]}
    r, (events, commentary, source) = _lines(monkeypatch, answer)
    assert source == "gemini" and commentary == ["6,200円で決着!", "おめでとう!"]
    assert [events[i]["line"] for i in _speaking(r)] == ["せりふ0", "せりふ1", "せりふ2"]
    assert next(e for e in events if e["kind"] == "final_duel")["line"] == auction_ai.FINAL_DUEL_LINE
    assert "8700" not in prompts[0] and "8,700" not in prompts[0] and "3700" not in prompts[0]  # 勝者の上限・最低落札価格は渡さない
    assert "絶対ほしい!" in prompts[0]


def test_unknown_amount_falls_back(monkeypatch):
    """Gemini が画面に無い金額(勝者の上限の推測など)を書いたら、全部を定型文にする。"""
    def answer(_):
        idx = _speaking(_result())
        return {"lines": [{"i": i, "line": "上限は８，７００円かな"} for i in idx], "commentary": ["a", "b"]}
    r, (events, commentary, source) = _lines(monkeypatch, answer)
    assert source == "fallback" and all(e["line"] for e in events)
    assert events[-1]["line"] == auction_ai.SOLD_LINES["osaka"]


def test_bad_shapes_fall_back(monkeypatch):
    for bad in (None, {}, {"lines": [], "commentary": ["a", "b"]}, {"lines": [{"i": 99, "line": "x"}], "commentary": ["a", "b"]}):
        _, (_, _, source) = _lines(monkeypatch, lambda _p, bad=bad: bad)
        assert source == "fallback"
    long = lambda _p: {"lines": [{"i": i, "line": "あ" * 61} for i in _speaking(_result())], "commentary": ["a", "b"]}
    assert _lines(monkeypatch, long)[1][2] == "fallback"


def test_sales_pitch(monkeypatch):
    monkeypatch.setattr(auction_ai, "_ask_json", lambda p, give_up=None: {"pitch": "さあ目玉の一品!3,000円から!上限を入れて参加しよう!"})
    assert auction_ai.generate_sales_pitch("カメラ", "説明", 3000, 5200)[1] == "gemini"
    monkeypatch.setattr(auction_ai, "_ask_json", lambda p, give_up=None: {"pitch": "最低落札価格は3,700円です!参加しよう!"})
    pitch, source = auction_ai.generate_sales_pitch("カメラ", "説明", 3000, 5200)
    assert source == "fallback" and "3,000円" in pitch and "5,200円" in pitch


def test_persona_fallback():
    assert auction_ai.persona_or_standard("osaka") == "osaka"
    assert auction_ai.persona_or_standard("hacker") == "standard"
    assert auction_ai.persona_or_standard(None) == "standard"

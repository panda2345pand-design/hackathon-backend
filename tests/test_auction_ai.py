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
    assert source == "gemini" and commentary == ["¥6,200で決着!", "おめでとう!"]  # 金額は検査の後で ¥ の形にそろえる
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
    assert source == "fallback" and "¥3,000" in pitch and "¥5,200" in pitch


def test_persona_fallback():
    assert auction_ai.persona_or_standard("osaka") == "osaka"
    assert auction_ai.persona_or_standard("hacker") == "standard"
    assert auction_ai.persona_or_standard(None) == "standard"


def test_every_persona_has_auction_lines_that_pass_the_line_checks():
    """2026-12-12 に足した 6 キャラもふくめ、1 対 1 の交渉と同じキャラが選べ、降りる・落札のひとことと実況用の説明がそろっている。
    定型文も Gemini のひとことと同じ検査(NG 語・字数・規約)を通る。"""
    from app.services import ai
    assert set(auction_ai.PERSONAS) == set(ai.PERSONAS) and len(auction_ai.PERSONAS) == 10
    for p in auction_ai.PERSONAS:
        assert auction_ai.persona_or_standard(p) == p and p in auction_ai.PERSONA_LABELS
        for line in [*auction_ai.DROP_LINES[p], auction_ai.SOLD_LINES[p]]:
            assert len(line) <= auction_ai.LINE_CHARS and not auction_ai._has_ng(line) and not ai.check_rules(line), (p, line)
        assert len(set(auction_ai.DROP_LINES[p])) == 3
    # 降りた人のキャラの定型文が使われる(同じキャラが続いても、文を回す)
    events = [{"kind": "drop", "persona": "neko", "price": 3000, "nickname": "a"},
              {"kind": "drop", "persona": "neko", "price": 3100, "nickname": "b"},
              {"kind": "sold", "persona": "samurai", "price": 3200, "nickname": "c"}]
    out, _ = auction_ai._fallback_lines(events, "sold", 3200, "本", "c")
    assert [e["line"] for e in out] == [*auction_ai.DROP_LINES["neko"][:2], auction_ai.SOLD_LINES["samurai"]]


# ---------- BE レビューの指摘 7・9・10 ----------
def test_fallback_commentary_says_how_the_price_was_set():
    """指摘 7:定型文の実況は事実どおり。2 番目の上限で決まったときだけ「2番目に高い上限」と言う。不成立で「上限は公開されません」と言わない。"""
    two = R.run([R.Bid("a", "あ", "osaka", 6000, 1), R.Bid("b", "い", "direct", 5000, 2)], 3000, 4000)
    one = R.run([R.Bid("a", "あ", "osaka", 6000, 1)], 3000, 4000)
    low_second = R.run([R.Bid("a", "あ", "osaka", 6000, 1), R.Bid("b", "い", "direct", 3500, 2)], 3000, 4000)
    none = R.run([R.Bid("a", "あ", "osaka", 3500, 1), R.Bid("b", "い", "direct", 3900, 2)], 3000, 4000)

    def commentary(r):
        return auction_ai.fallback_auction_lines("カメラ", r["events"], r["outcome"], r["final_price"], r["winner_nickname"],
                                                 r["second_highest_cap"], r["total_bidders"])[1]
    assert "2番目に高い上限で決まりました" in commentary(two)[1] and two["final_price"] == 5000
    assert "参加が1人" in commentary(one)[1] and "2番目" not in commentary(one)[1] and one["final_price"] == 4000
    assert "最低落札価格に届かなかった" in commentary(low_second)[1] and low_second["final_price"] == 4000
    assert commentary(none) == ["今回は最低落札価格に届かず、成立しませんでした。", "また挑戦してください!"]
    assert not any("公開されません" in c for r in (two, one, low_second, none) for c in commentary(r))


def test_lines_with_secret_guesses_or_slurs_fall_back(monkeypatch):
    """指摘 9:実況・ひとことに、上限・最低落札価格の推測、サクラ、悪口、「万」「千」で書いた知らない金額が入ったら定型文。"""
    for bad in ("主催者はサクラを使っています", "最低落札価格は四千円以下ですね", "たかしは貧乏やから降りるんやて", "上限は1万円だったそうです",
                "5千円の壁は厚かった"):
        def answer(_, bad=bad):
            return {"lines": [{"i": i, "line": "ええ勝負やった"} for i in _speaking(_result())], "commentary": [bad, "おめでとう"]}
        assert _lines(monkeypatch, answer)[1][2] == "fallback", bad


def test_sales_pitch_waits_5_seconds_and_rejects_unsupported_claims(monkeypatch):
    """指摘 10:セールストークは 5 秒で打ち切る(部屋を作るボタンを長く止めない)。指摘 9:商品の情報に無い誇張は使わない。"""
    seen = {}

    def ask(prompt, give_up=None):
        seen["give_up"] = give_up
        return {"pitch": "激レアで大人気、新品同様の極上カメラ!付属品も全部そろって保証付き!上限を入れて参加しよう!"}
    monkeypatch.setattr(auction_ai, "_ask_json", ask)
    pitch, source = auction_ai.generate_sales_pitch("カメラ", "1970年代の一眼レフ。", 3000, None)
    assert seen["give_up"] == auction_ai.PITCH_GIVE_UP_SECONDS == 5.0 and source == "fallback"
    monkeypatch.setattr(auction_ai, "_ask_json", lambda p, give_up=None: {"pitch": "1970年代の一眼レフ、3,000円から!上限を入れて参加しよう!"})
    assert auction_ai.generate_sales_pitch("カメラ", "1970年代の一眼レフ。", 3000, None)[1] == "gemini"


# ---------- 金額の書き方をそろえる(2026-12-12 の本物の Gemini で、セールストークが「３３００円」、競りが「5,800円」だった) ----------
def test_sales_pitch_amounts_are_written_like_the_rest_of_the_screen(monkeypatch):
    monkeypatch.setattr(auction_ai, "_ask_json", lambda p, give_up=None: {
        "pitch": "さあ注目！ケース付きで使用３か月！なんと開始価格３３００円からスタートです！上限を入れて参加しよう！"})
    pitch, source = auction_ai.generate_sales_pitch("イヤホン", "ケースあり。使用 3 か月。", 3300, None)
    assert source == "gemini"
    assert pitch == "さあ注目！ケース付きで使用3か月！なんと開始価格¥3,300からスタートです！上限を入れて参加しよう！"


def test_full_width_amount_not_in_the_material_is_still_rejected(monkeypatch):
    """整えるのは検査の後。全角で書かれた渡していない金額は、今までどおり定型文になる。"""
    monkeypatch.setattr(auction_ai, "_ask_json", lambda p, give_up=None: {"pitch": "相場は９，９００円！３３００円から！上限を入れて参加しよう!"})
    pitch, source = auction_ai.generate_sales_pitch("イヤホン", "説明", 3300, None)
    assert source == "fallback" and "9,900" not in pitch and "¥3,300" in pitch


def test_auction_lines_and_commentary_use_yen_sign(monkeypatch):
    r = _result()
    idx = _speaking(r)
    monkeypatch.setattr(auction_ai, "_ask_json", lambda prompt, give_up=None: {
        "lines": [{"i": i, "line": f"６２００円で{n}!"} for n, i in enumerate(idx)],
        "commentary": ["白熱の競り!", "みさき様が6,200円で競り勝ちました!"]})
    events, commentary, source = auction_ai.generate_auction_lines(
        "カメラ", r["events"], r["outcome"], r["final_price"], r["winner_nickname"], r["winner_persona"])
    assert source == "gemini" and commentary == ["白熱の競り!", "みさき様が¥6,200で競り勝ちました!"]
    assert [events[i]["line"] for i in idx] == [f"¥6,200で{n}!" for n in range(len(idx))]


def test_numbers_in_the_title_are_allowed_in_commentary(monkeypatch):
    """最終 BE レビュー 5-5:商品名の型番(「Nikon D5300」)を実況で言っても、定型文にしない。ほかの知らない金額は今までどおり落とす。"""
    r = _result()
    idx = _speaking(r)
    monkeypatch.setattr(auction_ai, "_ask_json", lambda prompt, give_up=None:
                        {"lines": [{"i": i, "line": "D5300、いいね!"} for i in idx], "commentary": ["Nikon D5300が落札!", "おめでとう!"]})
    _, _, source = auction_ai.generate_auction_lines("Nikon D5300", r["events"], r["outcome"], r["final_price"],
                                                     r["winner_nickname"], r["winner_persona"])
    assert source == "gemini"
    monkeypatch.setattr(auction_ai, "_ask_json", lambda prompt, give_up=None:
                        {"lines": [{"i": i, "line": "上限は8700円かな"} for i in idx], "commentary": ["Nikon D5300が落札!", "a"]})
    _, _, source = auction_ai.generate_auction_lines("Nikon D5300", r["events"], r["outcome"], r["final_price"],
                                                     r["winner_nickname"], r["winner_persona"])
    assert source == "fallback"


def test_strategy_goes_to_gemini_as_tone_only(monkeypatch):
    """戦略は Gemini への材料(口調・演出)として渡る。金額の材料(勝者の上限・最低落札価格)はやはり渡さない。"""
    prompts = []
    r = _result()
    monkeypatch.setattr(auction_ai, "_ask_json", lambda prompt, give_up=None: prompts.append(prompt))
    events, _, source = auction_ai.generate_auction_lines(
        "カメラ", r["events"], r["outcome"], r["final_price"], r["winner_nickname"], r["winner_persona"],
        strategies={"b1": "aggressive", "b3": "cautious"})
    assert source == "fallback"  # Gemini が返さなければ定型文
    assert auction_ai.STRATEGY_LABELS["aggressive"] in prompts[0] and auction_ai.STRATEGY_LABELS["cautious"] in prompts[0]
    assert "8700" not in prompts[0] and "3700" not in prompts[0]
    lines = {e["bid_id"]: e["line"] for e in events if e["kind"] in ("drop", "sold")}
    assert lines["b1"].startswith("攻めきった!") and lines["b3"].startswith("手の内はここまで。")
    assert not lines["b2"].startswith(("攻めきった", "手の内", "狙いどおり", "静かに"))  # 選ばなければふつう(前置きなし)


def test_winner_line_or_commentary_hinting_the_winner_could_pay_more_falls_back(monkeypatch):
    """落札した人の上限は、だれにも見せない。落札のひとこと・実況で「¥◯◯まで出すつもりだった」「まだ出せた」「余裕」と言ったら定型文。
    降りた人のひとことは、降りた価格が画面に出るので、ここでは見ない。実況の「¥◯◯まで競り上がった」はふつうの言い方なので通す。"""
    r = _result()
    sold_i = next(i for i, e in enumerate(r["events"]) if e["kind"] == "sold")
    final = f"{r['final_price']:,}円"
    for sold_line, commentary, ok in [
        ("やったで、落札や", f"{final}まで競り上がりました", True),
        (f"{final}まで出すつもりやったで", "おめでとう", False),
        ("まだまだ出せたけど落札や", "おめでとう", False),
        ("落札や、余裕やったわ", "おめでとう", False),
        ("やったで、落札や", "ふうたさんはまだ払える余裕がありそう", False),
        ("やったで、落札や", "ふうたさんの予算にはまだ余裕", False),
        ("全力で勝ちにいったで、落札や", "おめでとう", False),  # 「全力」は 1 対 1 の交渉と同じく、限度の近くを匂わせる言い方
        ("やったで、落札や", "ふうたさんが全力で競り勝ちました", False),
    ]:
        def answer(_, sold_line=sold_line, commentary=commentary):
            return {"lines": [{"i": i, "line": sold_line if i == sold_i else "ええ勝負やった"} for i in _speaking(_result())],
                    "commentary": [commentary, "おめでとう"]}
        assert (_lines(monkeypatch, answer)[1][2] == "gemini") is ok, (sold_line, commentary)


def test_commentary_naming_a_strategy_falls_back(monkeypatch):
    """戦略は手の内(部屋の GET の参加者一覧にも出さない)。会場のみんなが見る実況で、だれかの戦略の名前や言い換えを言ったら定型文。
    本人のひとことの口調に戦略がにじむのは、そのまま使う(本人が選んだ演出なので)。"""
    r = _result()
    sold_i = next(i for i, e in enumerate(r["events"]) if e["kind"] == "sold")
    for sold_line, commentary, ok in [
        ("やったで、落札や", "白熱の競り、決着です!", True),
        ("狙いどおりや、落札や", "白熱の競り、決着です!", True),  # 本人のひとことの口調は通す
        ("やったで、落札や", "最後は見事な攻めを見せた、ふうたさんが落札です!", False),
        ("やったで、落札や", "強気な攻防と静かな読み合いが交錯しました!", False),
        ("やったで、落札や", "控えめな作戦が実を結びました!", False),
        ("やったで、落札や", "ふうたさんの戦略が光りました!", False),
        ("やったで、落札や", "手の内を見せないまま、ふうたさんが落札!", False),
    ]:
        def answer(_, sold_line=sold_line, commentary=commentary):
            return {"lines": [{"i": i, "line": sold_line if i == sold_i else "ええ勝負やった"} for i in _speaking(_result())],
                    "commentary": [commentary, "おめでとう"]}
        assert (_lines(monkeypatch, answer)[1][2] == "gemini") is ok, (sold_line, commentary)


def test_prompt_tells_gemini_not_to_name_strategies_in_commentary(monkeypatch):
    """Gemini への指示でも、実況で戦略に触れないように言う(検査で落とすだけだと定型文が増えるため)。"""
    prompts = []
    _lines(monkeypatch, lambda prompt: prompts.append(prompt))
    assert "実況では、だれかの戦略" in prompts[0]
    assert "実況は、攻めの参加者がいれば" not in prompts[0]


def test_fallback_commentary_never_names_a_strategy():
    """定型文の実況も、戦略の言葉を含まない(Gemini の返事と同じ検査を通る)。"""
    r = _result()
    for strategies in ({}, {"b1": "aggressive", "b2": "cautious", "b3": "normal"}):
        _, commentary, _ = auction_ai.fallback_auction_lines("カメラ", r["events"], r["outcome"], r["final_price"],
                                                             r["winner_nickname"], strategies=strategies)
        assert not any(auction_ai._names_strategy(c) for c in commentary), commentary


def test_new_persona_and_strategy_combine_in_fallback_lines():
    """キャラ(新 6 種を含む 10 種)と戦略(3 種)は別の項目で、組み合わせても両方が効く。定型文は戦略の前置き + キャラの口調。"""
    bids = [R.Bid("b1", "たかし", "kyoto", 4400, 1), R.Bid("b2", "ふうた", "neko", 8700, 2),
            R.Bid("b3", "みさき", "samurai", 6200, 3)]
    r = R.run(bids, 3000, 3700)
    events, _, source = auction_ai.fallback_auction_lines(
        "カメラ", r["events"], r["outcome"], r["final_price"], r["winner_nickname"],
        strategies={"b1": "aggressive", "b2": "cautious", "b3": "normal"})
    lines = {e["bid_id"]: e["line"] for e in events if e["kind"] in ("drop", "sold")}
    assert source == "fallback"
    assert lines["b1"].startswith("攻めきった!") and lines["b1"].removeprefix("攻めきった!") in auction_ai.DROP_LINES["kyoto"]
    assert lines["b2"] == "静かに、いただきます。" + auction_ai.SOLD_LINES["neko"]
    assert lines["b3"] in auction_ai.DROP_LINES["samurai"]  # ふつうは前置きなし


def test_fallback_sold_lines_never_hint_the_winner_limit():
    """定型文の落札のひとことも、Gemini の返事と同じ検査(落札した人がもっと出せた・予算と読める言い方)を通る。
    10 種のキャラ × 3 種の戦略の前置きを総当たりで見る(執事の「ご予算の範囲にて」がこの検査に掛かっていた。Codex のレビュー)。"""
    for persona in auction_ai.PERSONAS:
        for strategy in auction_ai.STRATEGIES:
            line = auction_ai.STRATEGY_SOLD_PREFIX[strategy] + auction_ai.SOLD_LINES[persona]
            assert not auction_ai._hints_winner_limit(line, up_to=True), (persona, strategy, line)
            assert not auction_ai._has_ng(line), (persona, strategy, line)

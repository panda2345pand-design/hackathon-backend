"""AI インタビュー(POST /ai/story)のテスト:定型文への切り替え・金額と連絡先を伏せること・文ごとの検査・気になる点の保証・追加の質問。"""
import inspect

from app.services import ai, ai_story

TITLE, BRAND = "ニコン FM2 フィルムカメラ", "Nikon"
ANSWERS = [
    {"id": "why", "text": "大学の写真サークルに入ったときに先輩から譲ってもらった"},
    {"id": "use", "text": "4年間、旅行と学園祭で使った。シャッター音が気持ちいい"},
    {"id": "weak", "text": "露出計が少しずれるので、明るい所では1段暗めに撮っていた"},
    {"id": "pass", "text": "デジタルに移ったので。大事に使ってくれる人に"},
]
GOOD = [
    {"text": "大学の写真サークルに入ったとき、先輩から譲ってもらったカメラだそうです。", "from": ["why"]},
    {"text": "4年間、旅行や学園祭で使われ、シャッター音が気持ちいいとのことです。", "from": ["use"]},
    {"text": "露出計が少しずれるため、明るい所では1段暗めに撮っていたそうです。", "from": ["weak"]},
]


prompts_hedges: list = []


def _fake(monkeypatch, reply):
    """Gemini の返事を差し替える。渡されたプロンプトを記録して返す。"""
    prompts, hedges = [], []
    prompts_hedges[:] = [hedges]

    def fake(prompt, give_up=None, hedge_at=None, pool=None):
        prompts.append((prompt, give_up))
        hedges.append(hedge_at)
        return reply
    monkeypatch.setattr(ai, "_ask_json", fake)
    return prompts


def _build(answers=ANSWERS, extra_question=None):
    return ai_story.build(TITLE, "Electronics", "Good", BRAND, answers, extra_question)


def _masked(answers=ANSWERS):
    return ai_story._masked_answers(answers)[0]


# ---------- Gemini が使えないとき ----------
def test_without_gemini_key_answers_are_listed_with_labels():
    out = _build()  # conftest で Gemini のキーは空
    assert out["source"] == "fallback" and out["dropped"] == 0
    # Gemini が使えなくても、品の種類(カメラ=家電)の決まった深掘りの質問を出す
    assert [f["text"] for f in out["follow_ups"]] == list(ai_story.DEEP_DIVE_TEMPLATES["electronics"][1])
    assert {f["source"] for f in out["follow_ups"]} == {"template"} and out["follow_up"] == {"text": out["follow_ups"][0]["text"]}
    assert out["sentences"][0] == {"text": "入手のきっかけ:大学の写真サークルに入ったときに先輩から譲ってもらった", "from": ["why"]}
    assert [s["from"] for s in out["sentences"]] == [["why"], ["use"], ["weak"], ["pass"]]
    assert out["story"].split("\n")[2] == "・気になる点:露出計が少しずれるので、明るい所では1段暗めに撮っていた"


def test_timeout_falls_back(monkeypatch):
    prompts = _fake(monkeypatch, None)  # _ask_json は時間切れのとき None
    out = _build()
    assert out["source"] == "fallback" and prompts[0][1] == ai_story.STORY_GIVE_UP_SECONDS == 12.0
    # 紹介文と深掘りの質問は 1 回の問い合わせで作り、遅いときは 3・5.5・8 秒に重ねて出す
    assert len(prompts) == 1 and prompts_hedges[0] == [ai_story.STORY_HEDGE_AT] == [(3.0, 5.5, 8.0)]


def test_wrong_shape_falls_back(monkeypatch):
    for reply in ({"sentences": "文です"}, {"text": "x"}, {"sentences": None}):
        _fake(monkeypatch, reply)
        assert _build()["source"] == "fallback", reply


# ---------- 金額・連絡先を伏せる ----------
def test_money_is_masked_before_gemini(monkeypatch):
    answers = [{"id": "why", "text": "中古屋で3万円で買った"}, {"id": "pass", "text": "¥5,000で売りたい。３万５千円の価値はある"}]
    prompts = _fake(monkeypatch, None)
    out = _build(answers)
    prompt = prompts[0][0]
    for s in ("3万円", "5,000", "5000", "3万5千円", "35千"):
        assert s not in prompt and s not in out["story"], s
    assert "(金額)" in prompt and out["excluded_money"] is True and out["excluded_contact"] is False
    assert "(金額)" in out["story"]  # 定型文は伏せた後の答えを並べる


def test_contact_is_masked_before_gemini(monkeypatch):
    answers = [{"id": "pass", "text": "質問は 090-1234-5678 か foo.bar@example.com、https://example.com/x まで。www.example.jp も見て"}]
    prompts = _fake(monkeypatch, {"sentences": [{"text": "質問は(連絡先)までとのことです。", "from": ["pass"]}]})
    out = _build(answers)
    for s in ("090", "1234", "example", "foo.bar", "https"):
        assert s not in prompts[0][0] and s not in out["story"], s
    assert out["excluded_contact"] is True and out["excluded_money"] is False
    assert out["source"] == "fallback"  # 連絡先の言葉を含む文は捨てた → 全部落ちた


def test_prompt_has_no_price_arguments():
    for fn in (ai_story.build, ai_story.build_prompt):
        params = inspect.signature(fn).parameters
        assert not any("price" in p for p in params), fn


# ---------- 検査(guard)----------
def _guard(sentences, answers=ANSWERS):
    return ai_story.guard(sentences, _masked(answers), TITLE, BRAND)


def test_guard_keeps_grounded_sentences():
    kept, dropped = _guard(GOOD + [{"text": "Nikon のカメラで、デジタルに移ったので手放すそうです。", "from": ["pass"]}])
    assert dropped == 0 and len(kept) == 4  # 根拠にある数字(4・1)・英字(Nikon は商品名)・カタカナ(サークル・シャッター)は残る


def test_guard_drops_bad_text_and_from():
    bad = [
        {"text": "", "from": ["why"]}, {"text": 5, "from": ["why"]}, {"text": "あ" * 81, "from": ["why"]},  # 1
        {"text": "先輩から譲ってもらったそうです。", "from": []},  # 2:空
        {"text": "先輩から譲ってもらったそうです。", "from": ["color"]},  # 2:知らない id
        {"text": "先輩から譲ってもらったそうです。", "from": ["extra"]},  # 2:答えの無い id
        "文字列だけ",
    ]
    kept, dropped = _guard(bad + GOOD[:1])
    assert dropped == 7 and kept == GOOD[:1]


def test_guard_drops_money_and_contact():
    kept, dropped = _guard([
        {"text": "先輩から3万円で譲ってもらったそうです。", "from": ["why"]},  # 3:金額の形
        {"text": "お手頃な価格で譲ってもらったそうです。", "from": ["why"]},  # 3:値段の言葉
        {"text": "先輩から譲ってもらいました。詳しくは a@b.jp へ。", "from": ["why"]},  # 4
    ] + GOOD[:1])
    assert dropped == 3 and kept == GOOD[:1]


def test_guard_drops_numbers_not_in_answers():
    kept, dropped = _guard([
        {"text": "5年間、旅行と学園祭で使ったそうです。", "from": ["use"]},  # 5 は答えに無い
        {"text": "1段暗めに撮っていたそうです。", "from": ["use"]},  # 1 は weak の答えにあるが、根拠の use には無い
        GOOD[1],
    ])
    assert dropped == 2 and kept == [GOOD[1]]


def test_guard_drops_latin_and_katakana_not_in_answers():
    kept, dropped = _guard([
        {"text": "先輩から譲ってもらった Leica だそうです。", "from": ["why"]},  # 6
        {"text": "シャッター音が気持ちいいヴィンテージだそうです。", "from": ["use"]},  # 7
        {"text": "nikon のカメラを先輩から譲ってもらったそうです。", "from": ["why"]},  # 大文字小文字は区別しない → 残る
        {"text": "ーーー先輩から譲ってもらったそうです。", "from": ["why"]},  # 「ー」だけはカタカナ語に数えない → 残る
    ])
    assert dropped == 2 and [k["text"][:5] for k in kept] == ["nikon", "ーーー先輩"]


def test_guard_drops_hype_and_duplicates():
    hype_answers = ANSWERS + [{"id": "extra", "text": "限定モデルで、当時は大人気だった"}]
    kept, dropped = _guard([
        {"text": "大人気のカメラを先輩から譲ってもらったそうです。", "from": ["why"]},  # 8
        {"text": "おすすめのカメラだそうです。", "from": ["pass"]},  # 8
        {"text": "限定モデルで、当時は大人気だったそうです。", "from": ["extra"]},  # 答えにある誇張は残る
        GOOD[0], dict(GOOD[0]),  # 9:同じ文
    ], hype_answers)
    assert dropped == 3 and len(kept) == 2


def test_all_dropped_falls_back(monkeypatch):
    _fake(monkeypatch, {"sentences": [{"text": "大人気の極上カメラです。", "from": ["why"]},
                                      {"text": "5年使ったそうです。", "from": ["use"]}], "follow_up": "「旅行」ではどこで撮りましたか?"})
    out = _build()
    assert out["source"] == "fallback" and out["dropped"] == 2
    assert out["follow_ups"] == [{"text": "「旅行」ではどこで撮りましたか?", "source": "gemini"}]  # 質問は文とは別に検査して使う
    assert out["sentences"][0]["text"].startswith("入手のきっかけ:")


def test_gemini_reply_shape(monkeypatch):
    prompts = _fake(monkeypatch, {"sentences": GOOD + [{"text": "大人気です。", "from": ["why"]}],
                                  "follow_up": "「旅行」ではどんな場所を撮りましたか?"})
    out = _build()
    assert out == {"sentences": GOOD, "story": "".join(s["text"] for s in GOOD), "follow_up": {"text": "「旅行」ではどんな場所を撮りましたか?"},
                   "follow_ups": [{"text": "「旅行」ではどんな場所を撮りましたか?", "source": "gemini"}],
                   "dropped": 1, "excluded_money": False, "excluded_contact": False, "source": "gemini"}
    prompt = prompts[0][0]
    assert "[weak] 質問: 使ってわかった気になる点・弱点はありますか? 答え: 露出計" in prompt and "目立った傷や汚れなし" in prompt


def test_empty_answers_are_not_in_prompt(monkeypatch):
    prompts = _fake(monkeypatch, None)
    _build([{"id": "why", "text": "先輩から"}, {"id": "use", "text": "  "}])
    assert "[why]" in prompts[0][0] and "[use]" not in prompts[0][0]


# ---------- 気になる点の保証 ----------
def test_weak_answer_is_always_in_story(monkeypatch):
    _fake(monkeypatch, {"sentences": GOOD[:2], "follow_up": None})
    out = _build()
    assert out["source"] == "gemini" and out["sentences"][-1] == {
        "text": "気になる点(出品者の言葉):露出計が少しずれるので、明るい所では1段暗めに撮っていた", "from": ["weak"]}
    assert out["story"].endswith("1段暗めに撮っていた")


def test_story_is_at_most_400_chars_and_keeps_weak(monkeypatch):
    long = [{"id": "why", "text": "先輩" * 150}, {"id": "use", "text": "旅行" * 150}, {"id": "weak", "text": "露出計" * 100}]
    out = _build(long)  # fallback:合計 900 字を超える
    assert len(out["story"]) <= 400 and any(s["from"] == ["weak"] for s in out["sentences"])
    sentences = [{"text": "先輩" * 35 + "あいうえおか"[i], "from": ["why"]} for i in range(6)]
    _fake(monkeypatch, {"sentences": sentences + [{"text": "露出計" * 20 + "だそうです", "from": ["weak"]}]})
    out = _build(long)
    assert out["source"] == "gemini" and len(out["story"]) <= 400 and len(out["sentences"]) <= 6
    assert out["sentences"][-1]["from"] == ["weak"] and out["dropped"] >= 2


# ---------- 追加の質問 ----------
def test_follow_up_rules():
    answers = _masked()
    assert ai_story.valid_follow_up("「旅行」ではどんな場所を撮りましたか?", answers) == "「旅行」ではどんな場所を撮りましたか?"
    assert ai_story.valid_follow_up("「学園祭」で何を撮ったのですか", answers) == "「学園祭」で何を撮ったのですか"
    assert ai_story.valid_follow_up({"text": "「先輩」から付属品ももらいましたか？"}, answers) == "「先輩」から付属品ももらいましたか？"
    for bad in ("「旅行」ではいくらで買いましたか?", "「旅行」の最低価格はありますか?", "「旅行」の LINE を教えてもらえますか?",
                "「旅行」で撮った場所を教えてください。", "", None, 3, "「旅行」" + "あ" * 60 + "?",
                "「先輩」への希望額を教えていただけますか?",  # 別製品レビュー 1
                "大学では何に使いましたか?",                  # 引用が無い(答えに無い場面を前提にしうる。別製品レビュー 2)
                "「京都」ではどこを撮りましたか?"):          # 引いた言葉が答えに無い
        assert ai_story.valid_follow_up(bad, answers) is None, bad
    with_extra = _masked(ANSWERS + [{"id": "extra", "text": "海と山"}])
    assert ai_story.valid_follow_up("「旅行」ではどんな場所を撮りましたか?", with_extra) is None  # 追加の質問は 1 回だけ


def test_extra_question_goes_into_prompt(monkeypatch):
    prompts = _fake(monkeypatch, {"sentences": [{"text": "旅行では海と山を撮ったそうです。", "from": ["extra"]}],
                                  "follow_up": "ほかに撮ったものは?"})
    out = _build(ANSWERS + [{"id": "extra", "text": "海と山"}], "旅行ではどんな場所を撮りましたか?")
    assert "[extra] 質問: 旅行ではどんな場所を撮りましたか? 答え: 海と山" in prompts[0][0]
    assert out["follow_up"] is None and out["sentences"][0]["from"] == ["extra"]


# ---------- API ----------
def _post(client, body, headers=None):
    return client.post("/ai/story", json=body, headers=headers or {})


BODY = {"title": TITLE, "category": "Electronics", "condition": "Good", "brand": BRAND, "answers": ANSWERS, "extra_question": None}


def test_api_validation(client, users):
    assert _post(client, BODY).status_code == 401
    h = users["alice"]
    for key in ("min_price", "max_price", "price"):
        assert _post(client, {**BODY, key: 3000}, h).status_code == 422, key
    assert _post(client, {**BODY, "answers": [{"id": "why", "text": " "}, {"id": "use", "text": ""}]}, h).status_code == 422
    assert _post(client, {**BODY, "answers": ANSWERS + [{"id": "extra", "text": "海"}]}, h).status_code == 422
    assert _post(client, {**BODY, "answers": [ANSWERS[0], ANSWERS[0]]}, h).status_code == 422
    assert _post(client, {**BODY, "answers": [{"id": "color", "text": "白"}]}, h).status_code == 422
    assert _post(client, {**BODY, "answers": [{"id": "why", "text": "あ" * 301}]}, h).status_code == 422
    assert _post(client, {**BODY, "answers": []}, h).status_code == 422
    assert _post(client, {**BODY, "title": ""}, h).status_code == 422
    assert _post(client, {**BODY, "answers": [{"id": "why", "text": "a", "price": 1}]}, h).status_code == 422


def test_api_fallback_shape(client, users):
    r = _post(client, BODY, users["alice"])
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"sentences", "story", "follow_up", "follow_ups", "dropped", "excluded_money", "excluded_contact", "source"}
    assert body["source"] == "fallback" and body["sentences"][0]["from"] == ["why"]
    assert [f["source"] for f in body["follow_ups"]] == ["template", "template"]


def test_api_gemini_shape(client, users, monkeypatch):
    _fake(monkeypatch, {"sentences": GOOD, "follow_up": "「旅行」ではどんな場所を撮りましたか?"})
    body = _post(client, {k: v for k, v in BODY.items() if k != "extra_question"}, users["alice"]).json()
    assert body["source"] == "gemini" and body["sentences"] == GOOD
    assert body["follow_up"] == {"text": "「旅行」ではどんな場所を撮りましたか?"}
    body = _post(client, {**BODY, "answers": ANSWERS + [{"id": "extra", "text": "海と山"}], "extra_question": "どこを撮りましたか?"},
                 users["alice"]).json()
    assert body["follow_up"] is None and body["follow_ups"] == []


# ---------- 深掘りの質問(follow_ups) ----------
def test_item_kind_from_title_then_category():
    assert ai_story.item_kind("青チャート 数学IA 参考書", "Books") == "exam"
    assert ai_story.item_kind("東大の赤本 2025", None) == "exam"
    assert ai_story.item_kind("ユニクロ ダウンジャケット", "Other") == "clothes"
    assert ai_story.item_kind("村上春樹 ノルウェイの森", "Books") == "books"
    assert ai_story.item_kind("ワイヤレスイヤホン", None) == "electronics"
    assert ai_story.item_kind("何か", "Women") == "clothes" and ai_story.item_kind("何か", None) == "other"


def test_two_gemini_follow_ups_and_quoted_words_must_be_in_answers(monkeypatch):
    _fake(monkeypatch, {"sentences": GOOD, "follow_ups": [
        "「学園祭」ではどんなものを撮りましたか?",
        "「京都」ではどこを撮りましたか?",       # 答えに無い言葉を引いている → 捨てる
        "いくらで買いましたか?",                 # 値段 → 捨てる
        "「シャッター音」のほかに好きな所は?",
        "「旅行」は 3 つ目の質問ですか?",          # 2 個まで
    ]})
    out = _build()
    assert out["follow_ups"] == [{"text": "「学園祭」ではどんなものを撮りましたか?", "source": "gemini"},
                                 {"text": "「シャッター音」のほかに好きな所は?", "source": "gemini"}]


def test_no_valid_gemini_follow_up_uses_kind_templates(monkeypatch):
    _fake(monkeypatch, {"sentences": GOOD, "follow_ups": ["値段はいくらですか?", "「京都」は?"]})
    out = ai_story.build("青チャート 数学IA", "Books", "Good", None, ANSWERS, None)
    assert out["source"] == "gemini"
    assert [f["text"] for f in out["follow_ups"]] == list(ai_story.DEEP_DIVE_TEMPLATES["exam"][1])


def test_timeout_still_gives_template_follow_ups(monkeypatch):
    prompts = _fake(monkeypatch, None)
    out = ai_story.build("ユニクロ ダウンジャケット", "Men", "Good", None, ANSWERS, None)
    assert out["source"] == "fallback" and prompts[0][1] == ai_story.STORY_GIVE_UP_SECONDS
    assert out["follow_ups"][0] == {"text": "どんな場面で着ましたか?", "source": "template"}


def test_kind_angle_goes_into_prompt(monkeypatch):
    prompts = _fake(monkeypatch, None)
    ai_story.build("青チャート 数学IA", "Books", "Good", None, ANSWERS, None)
    assert "どの単元・科目で役に立ったか" in prompts[0][0] and "follow_ups" in prompts[0][0]


def test_two_extra_answers_go_into_prompt_and_stop_follow_ups(monkeypatch):
    prompts = _fake(monkeypatch, {"sentences": [{"text": "学園祭では模擬店を撮ったそうです。", "from": ["extra"]},
                                                {"text": "暗い室内は苦手だったそうです。", "from": ["extra2"]}],
                                  "follow_ups": ["「模擬店」は?"]})
    answers = ANSWERS + [{"id": "extra", "text": "模擬店"}, {"id": "extra2", "text": "暗い室内は苦手"}]
    out = ai_story.build(TITLE, "Electronics", "Good", BRAND, answers, "学園祭で何を撮った?", "苦手な場面は?")
    assert "[extra] 質問: 学園祭で何を撮った? 答え: 模擬店" in prompts[0][0]
    assert "[extra2] 質問: 苦手な場面は? 答え: 暗い室内は苦手" in prompts[0][0]
    assert out["follow_ups"] == [] and out["follow_up"] is None
    assert [s["from"] for s in out["sentences"][:2]] == [["extra"], ["extra2"]]


def test_api_extra2_needs_its_question(client, users):
    h = users["alice"]
    answers = ANSWERS + [{"id": "extra2", "text": "海"}]
    assert _post(client, {**BODY, "answers": answers}, h).status_code == 422
    assert _post(client, {**BODY, "answers": answers, "extra_question2": "どこ?"}, h).status_code == 200


# ---------- レビュー(review_assist_be.md W5-1〜3)で見つかった抜け道 ----------
def test_weak_is_added_when_from_says_weak_but_the_text_does_not(monkeypatch):
    """from に weak と付けただけで弱点に触れない文では、補いを出す(札ではなく中身で見る)。"""
    _fake(monkeypatch, {"sentences": [
        {"text": "大学の写真サークルで先輩から譲ってもらったそうです。", "from": ["why", "weak"]}, GOOD[1]]})
    out = _build()
    assert out["source"] == "gemini" and out["sentences"][-1]["text"].startswith(ai_story.WEAK_PREFIX)


def test_softened_weak_sentence_is_dropped_and_original_is_shown(monkeypatch):
    _fake(monkeypatch, {"sentences": [GOOD[0], {"text": "露出計のずれは気にならない程度で、撮影には支障がないそうです。", "from": ["weak"]}]})
    out = _build()
    assert out["dropped"] == 1 and "気にならない" not in out["story"]
    assert out["sentences"][-1] == {"text": ai_story.WEAK_PREFIX + ANSWERS[2]["text"], "from": ["weak"]}


def test_paraphrased_weak_sentence_counts_as_covered(monkeypatch):
    _fake(monkeypatch, {"sentences": GOOD})  # 言い換え(「ずれるので」→「ずれるため」)でも中身は入っている
    assert not any(s["text"].startswith(ai_story.WEAK_PREFIX) for s in _build()["sentences"])


def test_guard_drops_kanji_only_claims_not_in_answers():
    kept, dropped = _guard([
        {"text": "傷や汚れは一切なく、動作も良好な美品だそうです。", "from": ["use"]},  # 状態・動作
        {"text": "箱と説明書が付属し、保証書も残っているとのことです。", "from": ["use"]},  # 付属品・保証
        {"text": "祖父の形見として大切に保管されていたそうです。", "from": ["why"]},  # 来歴
        {"text": "キズもサビもなく、プロも使う名機だそうです。", "from": ["use"]},  # カタカナ 2 字
        {"text": "数回しか使っていない未使用に近い品だそうです。", "from": ["why"]},  # 回数・きれいさ
        GOOD[0],
    ])
    assert dropped == 5 and kept == [GOOD[0]]


def test_guard_keeps_claims_that_are_in_answers():
    answers = [{"id": "why", "text": "祖父の形見。箱と説明書もある"}, {"id": "weak", "text": "角に小さな傷がある"},
               {"id": "use", "text": "大事に10年使った。今も問題なく動く"}]
    kept, dropped = _guard([
        {"text": "祖父の形見で、箱と説明書もあるそうです。", "from": ["why"]},
        {"text": "角に小さな傷があるとのことです。", "from": ["weak"]},
        {"text": "10年大切に使い、今も問題なく動くそうです。", "from": ["use"]},  # 大事→大切(同じ組の語)
    ], answers)
    assert dropped == 0 and len(kept) == 3


def test_money_without_yen_is_masked(monkeypatch):
    answers = [{"id": "why", "text": "3万で買った。定価は12000だった"}, {"id": "pass", "text": "最低でも2万は欲しい。5000で買う人がいれば"},
               {"id": "use", "text": "二万の価値はある。20000yen か USD 200 くらい"}]
    prompts = _fake(monkeypatch, None)
    out = _build(answers)
    for s in ("3万", "12000", "2万", "5000", "二万", "20000", "200"):
        assert s not in prompts[0][0] and s not in out["story"], s
    assert out["excluded_money"] is True and "定価は(金額)" in prompts[0][0] and "(金額)で買った" in prompts[0][0]
    for keep in ("4年間使った", "2019年に買った", "300ページの本", "充電は100%"):  # 値段でない数字は伏せない
        assert ai_story.mask(keep) == (keep, False, False), keep


def test_spaced_phone_and_sns_ids_are_masked(monkeypatch):
    answers = [{"id": "pass", "text": "090 1234 5678 か 090ー1234ー5678、+81 90-1234-5678 へ。LINE ID は fuuta_0123、インスタ @fuuta_cam、"
                                      "詳しくは example.com"}]
    prompts = _fake(monkeypatch, None)
    out = _build(answers)
    for s in ("1234", "5678", "fuuta", "example"):
        assert s not in prompts[0][0] and s not in out["story"], s
    assert out["excluded_contact"] is True
    assert ai_story.mask("1000000回撮った") == ("1000000回撮った", False, False)  # 数字の途中から電話と見ない
    kept, dropped = _guard([{"text": "質問は LINE で受け付けるそうです。", "from": ["pass"]}],
                           [{"id": "pass", "text": "質問は LINE で受け付ける"}])
    assert dropped == 1  # 連絡の手段に触れる文は、答えにあっても使わない


def test_online_is_not_masked_as_line_id():
    """最終 BE レビュー 5-9:「オンライン」の「ライン」を LINE の ID と見て伏せない。「ライン fuuta_0123」は今までどおり伏せる。"""
    assert ai_story.mask("オンラインのZOZOで買った")[0] == "オンラインのZOZOで買った"
    assert "fuuta" not in ai_story.mask("ライン fuuta_0123 まで")[0]

"""Gemini が遅い回の対策(3秒で返らなければもう1本出して、先に返った方を使う。決めた秒数であきらめる)のテスト。"""
import time
from types import SimpleNamespace

from app.services import ai


def _fake(monkeypatch, delays):
    calls = []

    def generate(prompt):
        i = len(calls)
        calls.append(i)
        time.sleep(delays[i])
        return SimpleNamespace(text='{"n": %d}' % i)

    monkeypatch.setattr(ai, "_gemini", lambda: object())
    monkeypatch.setattr(ai, "_generate", generate)
    monkeypatch.setattr(ai, "HEDGE_AFTER_SECONDS", 0.1)
    return calls


def test_fast_answer_is_not_duplicated(monkeypatch):
    calls = _fake(monkeypatch, [0.0])
    assert ai._ask_json("x") == {"n": 0}
    assert len(calls) == 1


def test_slow_answer_triggers_second_call_and_first_result_wins(monkeypatch):
    calls = _fake(monkeypatch, [1.0, 0.0])
    t0 = time.monotonic()
    assert ai._ask_json("x") == {"n": 1}
    assert len(calls) == 2
    assert time.monotonic() - t0 < 0.8


# ---------- あきらめるまでの時間 ----------
def test_give_up_counts_from_the_first_call_including_the_hedge_wait(monkeypatch):
    """give_up を渡すと、最初の1本を出したときから数える(2本目を待った時間を足さない)。2本とも遅ければ None。"""
    calls = _fake(monkeypatch, [1.5, 1.5])
    monkeypatch.setattr(ai, "HEDGE_AFTER_SECONDS", 0.3)
    t0 = time.monotonic()
    assert ai._ask_json("x", give_up=0.5) is None
    waited = time.monotonic() - t0
    assert len(calls) == 2  # 2本目は、あきらめる時間の中で出している
    assert 0.5 <= waited < 0.75  # 2本目を出してから数え直すと 0.3 + 0.5 = 0.8 秒になる


def test_answer_before_give_up_is_used(monkeypatch):
    calls = _fake(monkeypatch, [0.05])
    assert ai._ask_json("x", give_up=1.0) == {"n": 0}  # 1本目が間に合う
    assert len(calls) == 1
    calls = _fake(monkeypatch, [1.5, 0.0])
    assert ai._ask_json("x", give_up=1.0) == {"n": 1}  # 1本目が遅くても、2本目が間に合えば使う
    assert len(calls) == 2


def test_give_up_shorter_than_the_hedge_wait_makes_no_second_call(monkeypatch):
    calls = _fake(monkeypatch, [1.5])
    monkeypatch.setattr(ai, "HEDGE_AFTER_SECONDS", 3.0)
    t0 = time.monotonic()
    assert ai._ask_json("x", give_up=0.2) is None
    assert len(calls) == 1 and time.monotonic() - t0 < 1.0


def test_default_give_up_is_unchanged(monkeypatch):
    """give_up を渡さない機能(説明文・禁止物チェック・交渉アシストなど)は今までどおり:2本目を出すまでの 3 秒 + そこから 25 秒。"""
    assert (ai.HEDGE_AFTER_SECONDS, ai.GIVE_UP_SECONDS, ai.NEGOTIATION_GIVE_UP_SECONDS) == (3.0, 25.0, 10.0)
    calls = _fake(monkeypatch, [1.5, 1.5])
    monkeypatch.setattr(ai, "HEDGE_AFTER_SECONDS", 0.3)
    monkeypatch.setattr(ai, "GIVE_UP_SECONDS", 0.4)
    t0 = time.monotonic()
    assert ai._ask_json("x") is None
    assert len(calls) == 2 and 0.7 <= time.monotonic() - t0 < 1.2


def test_only_the_negotiation_lines_use_the_short_give_up(monkeypatch):
    """短い打ち切りを渡すのは AI 同士の交渉のせりふ・出品の審査(check、8 秒)・価格予測の前の英訳(title_for_ml、8 秒)だけ。
    ほかの機能は give_up を渡さない(= 今までどおり)。"""
    seen = []
    monkeypatch.setattr(ai, "_gemini", lambda: object())
    monkeypatch.setattr(ai, "_ask_json", lambda prompt, **kwargs: seen.append(kwargs) or None)
    ai.describe("本", "Books", "Good", None, None)
    ai.check("本", "説明", "Books")
    ai.negotiate("本", 5000, None, 4000)
    ai.title_for_ml("まだ英訳していない本")
    ai.describe_image(b"x", "image/png", ["Books"], ["Good"])
    assert seen == [{}, {"give_up": ai.CHECK_GIVE_UP_SECONDS}, {}, {"give_up": ai.TRANSLATE_GIVE_UP_SECONDS}, {}]
    rounds = [{"round": 1, "buyer_offer": 3900, "seller_ask": 4800}, {"round": 2, "buyer_offer": 4300, "seller_ask": 4300}]
    assert ai.negotiation_messages("本", rounds, "agreed", 4300)[1] == "fallback"
    assert seen[5:] == [{"give_up": 10.0}]


# ---------- あきらめた呼び出しがスレッドを埋めても、ほかの機能は Gemini を使える(最終 BE レビュー 5-3) ----------
def test_abandoned_slow_calls_do_not_starve_other_features(monkeypatch):
    """遅い審査を 4 回あきらめても(1回 2本、計 8本がスレッドに残る)、次の呼び出しは Gemini の答えを使える。
    上限が 8 本のときは、ここで Gemini に1本も送れずに None(定型文)になっていた。"""
    import threading
    release = threading.Event()
    sent = []

    def generate(prompt):
        sent.append(prompt)
        if prompt == "slow":
            release.wait(10)  # 返らない Gemini(テストの終わりに放す)
        return SimpleNamespace(text='{"ok": "%s"}' % prompt)

    monkeypatch.setattr(ai, "_gemini", lambda: object())
    monkeypatch.setattr(ai, "_generate", generate)
    monkeypatch.setattr(ai, "HEDGE_AFTER_SECONDS", 0.05)
    try:
        for _ in range(4):
            assert ai._ask_json("slow", give_up=0.15) is None
        assert sent.count("slow") == 8  # 4回 × 2本がスレッドに残っている
        assert ai._ask_json("fast", give_up=1.0) == {"ok": "fast"}
        assert ai.GEMINI_MAX_WORKERS >= 32
    finally:
        release.set()


# ---------- 何本目まで出すか(hedge_at) ----------
def test_hedge_at_sends_a_third_call_when_the_first_two_are_slow(monkeypatch):
    """AI インタビューは 3・5.5・8 秒に重ねて出す。1・2 本目がどちらも遅い回でも、3 本目が間に合えば使う。"""
    calls = _fake(monkeypatch, [2.0, 2.0, 0.0])
    t0 = time.monotonic()
    assert ai._ask_json("x", give_up=1.5, hedge_at=(0.2, 0.5)) == {"n": 2}
    assert len(calls) == 3 and time.monotonic() - t0 < 1.0


def test_hedge_at_sends_nothing_more_once_an_answer_is_back(monkeypatch):
    calls = _fake(monkeypatch, [0.3, 0.0])
    assert ai._ask_json("x", give_up=1.5, hedge_at=(0.1, 0.5)) == {"n": 1}
    time.sleep(0.5)
    assert len(calls) == 2  # 2 本目が返ったので、0.5 秒の 3 本目は出していない

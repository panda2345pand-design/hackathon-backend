"""Gemini を使う処理(ユースケース層)。説明文の生成・出品禁止物のチェック・価格交渉の手伝い。

設計の考え方:
- Gemini が使えない(キーが無い・失敗・時間切れ)ときも機能は止めず、決め打ちの応答を返して source="fallback" と明示する。
- 「判定」は説明できる形にする:禁止物はまずキーワードの規則で見て、次に Gemini。交渉の通りやすさは数字の規則で決め、Gemini は文章だけを書く。
"""
import json
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
import logging
import re
import threading
import time
import unicodedata

from app.config import settings
from app.ml.predictor import category_label_ja, condition_label_ja
from app.services import negotiation_rule

log = logging.getLogger(__name__)
_client = None

# 規則で止めるもの(メルカリの「禁止されている出品物」を参考にした代表例。全部ではない)
PROHIBITED_RULES: list[tuple[str, list[str]]] = [
    ("武器・危険物は出品できません", ["拳銃", "実銃", "銃弾", "火薬", "爆発物", "スタンガン", "handgun", "firearm", "ammunition", "explosive"]),
    ("医薬品・処方薬は出品できません", ["処方薬", "処方箋", "医薬品", "睡眠薬", "prescription drug"]),
    ("違法薬物は出品できません", ["大麻", "覚醒剤", "コカイン", "マリファナ", "cannabis", "cocaine", "marijuana"]),
    ("偽ブランド品・コピー商品は出品できません", ["偽物", "コピー品", "レプリカ", "スーパーコピー", "n級", "fake", "replica", "counterfeit"]),
    ("たばこ・電子たばこのリキッド(ニコチン入り)は出品できません", ["たばこ", "タバコ", "煙草", "ニコチン", "cigarette", "nicotine"]),
    ("現金・金券類・個人情報は出品できません", ["現金", "紙幣", "クレジットカード", "口座", "個人情報", "名簿"]),
    ("生き物は出品できません", ["生体", "子犬", "子猫", "live animal"]),
]


# _ask_json とウォームアップで同じ設定を使う(同じ経路を温めるため、1か所にまとめる)
# thinking_budget=0:考える時間を切る。実測で 1回 8秒 → 2秒(2026-11-14)。短い文章と判定には十分
# system_instruction の1文は速さのため。thinking_budget=0 だけでは、約半分の回でモデルが考えてしまい 5〜13 秒かかった。
# この1文を足すと 10回中10回 考えずに 1.3〜3.4 秒で返った(2026-11-15 実測)
_GEN_CONFIG = {"response_mime_type": "application/json", "temperature": 0.4, "thinking_config": {"thinking_budget": 0},
               "system_instruction": "考える過程は不要です。すぐに答えだけを出力してください。"}


def _configured() -> bool:
    """Gemini の接続先が設定されているか(クライアントは作らずに、設定だけを見る)。"""
    return bool(settings.gemini_api_key or (settings.gemini_use_vertex and settings.gemini_project))


def _gemini():
    """Gemini のクライアント(使えなければ None)。API キー方式と Vertex AI 方式の両方に対応。"""
    global _client
    if _client is not None:
        return _client
    try:
        from google import genai
        if settings.gemini_api_key:
            _client = genai.Client(api_key=settings.gemini_api_key)
        elif settings.gemini_use_vertex and settings.gemini_project:
            _client = genai.Client(vertexai=True, project=settings.gemini_project, location=settings.gemini_location)
    except Exception as e:
        log.warning("Gemini client unavailable: %r", e)
    return _client


def _generate(prompt):
    """Gemini を1回呼ぶ。かかった時間と「考えるのに使ったトークン数」をログに出す。
    prompt は文字列。写真を見せるときだけ [写真, 文字列] のリスト(describe_image)。"""
    t0 = time.monotonic()
    r = _gemini().models.generate_content(model=settings.gemini_model, contents=prompt, config=_GEN_CONFIG)
    usage = getattr(r, "usage_metadata", None)
    log.info("Gemini call %.1fs (thoughts=%s)", time.monotonic() - t0, getattr(usage, "thoughts_token_count", None))
    return r


# 同じ問い合わせをもう1本出すまでの待ち時間(秒)と、そこからあきらめるまでの時間(秒)。最初から数えると 3 + 25 = 28 秒
HEDGE_AFTER_SECONDS, GIVE_UP_SECONDS = 3.0, 25.0
# AI 同士の交渉のせりふだけは、最初の1本を出したときから数えて 10 秒であきらめ、定型のせりふにする(買い手が画面の前で待っている。金額と結果は規則で決まっている)。
# なぜ 10 秒か:本番のログ(2026-12-07〜09 の 34 回)で 1 回の中央値は 3.2 秒。AI 交渉 5 回のうち 4 回は 2.8〜6.5 秒で返り、残りの 1 回は 28 秒待っても返らなかった
NEGOTIATION_GIVE_UP_SECONDS = 10.0
# 出品の審査(check)は 8 秒であきらめ、キーワードの規則だけの審査で進む(source は "fallback")。
# なぜ:出品者は「出品する」を押して待っている。2026-12-12 の本物の Gemini での確認で、審査が 28 秒返らず、出品ボタンが 30 秒回った。
# 禁止物のキーワードの規則は Gemini より前に必ず通るので、あきらめても規則の審査は残る
CHECK_GIVE_UP_SECONDS = 8.0
# 呼び出しのスレッドの上限。あきらめた呼び出しも、Gemini が返すまでスレッドを1本ずつ持ったままになる(打ち切れない)。
# 1回あきらめると 2本(3秒で出す2本目もふくむ)残るので、8本だと遅い回が4回重なっただけで全部埋まり、
# そのあいだは交渉・店員・競り・査定が Gemini に1本も送れずに定型文になっていた(最終 BE レビュー 5-3)。
# スレッドは返事を待つだけで軽いので 32 本にする(遅い回が16回重なるまで埋まらない)
GEMINI_MAX_WORKERS = 32
_pool = ThreadPoolExecutor(max_workers=GEMINI_MAX_WORKERS, thread_name_prefix="gemini")


def _ask_json(prompt, give_up: float | None = None, hedge_at: tuple[float, ...] | None = None,
              pool: ThreadPoolExecutor | None = None) -> dict | None:
    """Gemini に JSON で答えさせる。失敗したら None(呼び出し側が fallback に切り替える)。

    遅い回への対策(2026-11-15 実測):同じ問い合わせでも、約2秒で返る回と 5〜13秒かかる回がある。
    原因は、thinking_budget=0 を指定してもモデルが考えてしまう回があること(ログの thoughts が 400〜1800 トークンの回が遅い)。
    モデル側の動きでこちらからは止められないので、3秒たっても返らなければ同じ問い合わせをもう1本出し、先に返った方を使う。
    代わりに、遅い回は Gemini を2回呼ぶ分だけ料金が増える。

    give_up:最初の1本を出したときから数えて、あきらめるまでの秒数(2本目を待つ時間もこの中に入る)。
    渡さなければ今までどおり HEDGE_AFTER_SECONDS + GIVE_UP_SECONDS(28 秒)。
    hedge_at:最初の1本から数えて、まだ答えが無ければ同じ問い合わせをもう1本出す時刻(秒)の並び。既定は HEDGE_AFTER_SECONDS の 1 回だけ。
      渡したときは、走っている問い合わせが全部失敗(例外・JSON でない)していても、残りの時刻にはもう1本出す(一時的な失敗で定型文にしない)。
      渡さないほかの機能は今までどおり、全部失敗したらすぐ None。
    pool:問い合わせを走らせるスレッドの池(既定は共有の _pool)。AI インタビューは専用の池を渡し、ほかの機能とスレッドを取り合わない。
    答えが返った・あきらめたときは、まだ始まっていない問い合わせを取り消す。走っているものは止められないので、結果を待たずに捨てる。
    """
    if not _gemini():
        return None
    if give_up is None:
        give_up = HEDGE_AFTER_SECONDS + GIVE_UP_SECONDS
    retry_after_failure = hedge_at is not None
    pool = pool or _pool
    t0 = time.monotonic()
    pending = {pool.submit(_generate, prompt)}
    launches = sorted(h for h in (hedge_at if retry_after_failure else (HEDGE_AFTER_SECONDS,)) if h < give_up)
    try:
        while pending or (retry_after_failure and launches):
            elapsed = time.monotonic() - t0
            if elapsed >= give_up:
                log.warning("Gemini call timed out after %.0fs", elapsed)
                return None
            until = min(launches[0], give_up) if launches else give_up
            if pending:
                done, pending = wait(pending, timeout=max(0.0, until - elapsed), return_when=FIRST_COMPLETED)
            else:  # 走っている問い合わせが全部失敗した。次の時刻まで待ってから出し直す
                time.sleep(max(0.0, until - elapsed))
                done = set()
            for f in done:
                try:
                    data = json.loads(f.result().text)
                    if isinstance(data, dict):
                        return data
                except Exception as e:  # 片方が失敗しても、もう片方を待つ
                    log.warning("Gemini call failed: %r", e)
            # 次の時刻を過ぎたら、同じ問い合わせをもう1本出す(ほかの機能は、まだ返っていない回があるときだけ)
            if launches and time.monotonic() - t0 >= launches[0] and (pending or retry_after_failure):
                launches.pop(0)
                pending.add(pool.submit(_generate, prompt))
        return None
    finally:
        for f in pending:
            f.cancel()  # 始まっていなければ取り消す。走っているものは結果を捨てる(待たない)


# ---------- ウォームアップ(起動直後の1回目だけ遅い問題への対策) ----------
def _warm_up_job() -> None:
    """クライアントを作り、ごく短い問い合わせを1回だけ投げる。何が起きても例外は外に出さない。"""
    t0 = time.monotonic()
    try:
        client = _gemini()
        if not client:
            return
        client.models.generate_content(model=settings.gemini_model, contents='出力は JSON: {"ok": true}', config=_GEN_CONFIG)
        log.info("Gemini warm-up done in %.1fs", time.monotonic() - t0)
    except Exception as e:  # 失敗しても本番の呼び出しは普通に動く(1回目が遅いままになるだけ)
        log.warning("Gemini warm-up failed after %.1fs: %r", time.monotonic() - t0, e)


def warm_up() -> threading.Thread | None:
    """起動時に呼ぶ。別スレッドで Gemini を温める(起動は待たせない)。

    なぜ:Cloud Run の新しいインスタンスでは、1回目の /ai/describe だけサーバー側で 10〜12 秒かかった(2回目以降は 2〜5 秒。実測)。
    クライアントの作成・Vertex の認証・接続の確立が1回目に乗るため。それを利用者の最初の操作より前に済ませておく。
    - Gemini が未設定なら何もしない(テストとローカルはオフラインのまま・速いまま)。
    - daemon スレッドなので、終了時にこのスレッドを待たない。
    """
    if not _configured():
        return None
    try:
        t = threading.Thread(target=_warm_up_job, name="gemini-warm-up", daemon=True)
        t.start()
        return t
    except Exception as e:
        log.warning("Gemini warm-up thread could not start: %r", e)
        return None


# ---------- 0. 商品名を英語にする(価格予測モデルは英語の単語しか知らないため) ----------
_en_cache: dict[str, str] = {}
# 英訳を待つのは 8 秒まで。過ぎたら元の商品名のまま予測する(モデルはカテゴリ・ブランド・状態だけで決める。今までと同じ逃げ道)。
# 呼ばれる道はどれも利用者が待っている:出品(POST /items。価格予測とクラスタで 2 回)、「AI に価格を聞く」(POST /ai/price)、
# 商品ページの目安(GET /items/{id}/price-estimate)、AI 店員の相場(ai_clerk.market。こちらは 2.5 秒で先に見切る)。
# AI 交渉・ライブ競りは出品時に保存した目安額を使い、英訳を呼ばない。写真査定は ASCII の英語名を渡すので呼ばない。
TRANSLATE_GIVE_UP_SECONDS = 8.0
# 英訳をあきらめた商品名は、しばらく Gemini に聞き直さない。出品では価格予測とクラスタ付与が続けて英訳を求めるので、
# 1 回目をあきらめた直後の 2 回目でまた 8 秒待たせないため(2026-12-12 の本物の Gemini では、出品の英訳が 3.3〜12.9 秒だった)
TRANSLATE_RETRY_AFTER_SECONDS = 60.0
_en_failed: dict[str, float] = {}


def title_for_ml(title: str) -> tuple[str, bool]:
    """日本語などが入った商品名を、価格予測・クラスタ用に英語へ直す。返り値は (モデルに渡す商品名, 翻訳したか)。
    英数字だけならそのまま。Gemini が使えなければ元のまま(その場合、モデルはカテゴリ・ブランド・状態だけで決める)。"""
    if title.isascii():
        return title, False
    if title in _en_cache:
        return _en_cache[title], True
    failed_at = _en_failed.get(title)
    if failed_at is not None and time.monotonic() - failed_at < TRANSLATE_RETRY_AFTER_SECONDS:
        return title, False
    data = _ask_json("次のフリマ商品の名前を、米国のフリマアプリの出品タイトルのような短い英語に直してください。"
                     "ブランド名・型番はそのまま。情報を足さない。\n"
                     f"商品名: {title}\n" '出力は JSON: {"title_en": "..."}', give_up=TRANSLATE_GIVE_UP_SECONDS)
    en = (data or {}).get("title_en")
    if isinstance(en, str) and en.strip():
        _en_cache[title] = en.strip()[:100]
        _en_failed.pop(title, None)
        return _en_cache[title], True
    if _gemini():  # Gemini が未設定のときは聞き直しても同じなので、覚えておく意味が無い
        _en_failed[title] = time.monotonic()
    return title, False


# ---------- 1. 説明文の生成 ----------
def describe(title: str, category: str, condition: str, brand: str | None, keywords: str | None) -> dict:
    data = _ask_json(
        "あなたはフリマアプリの出品を手伝うアシスタントです。次の商品の説明文を日本語で書いてください。\n"
        "条件:120〜200字。事実として与えられた情報だけを使い、付属品・サイズ・購入時期など与えられていないことは書かない。"
        "誇大な表現(最高・絶対など)は使わない。最後に購入者への一言を1文。\n"
        f"商品名: {title}\nカテゴリ: {category}\n状態: {condition}\nブランド: {brand or '不明'}\n出品者のメモ: {keywords or 'なし'}\n"
        '出力は JSON: {"description": "..."}')
    if data and isinstance(data.get("description"), str) and data["description"].strip():
        return {"description": data["description"].strip(), "source": "gemini"}
    parts = [f"{brand}の" if brand else "", f"{title}です。", f"カテゴリは{category_label_ja(category)}、状態は「{condition_label_ja(condition)}」です。"]
    if keywords:
        parts.append(f"{keywords}。")
    parts.append("気になる点があれば購入前にご質問ください。")
    return {"description": "".join(parts), "source": "fallback"}


# ---------- 金額の書き方をそろえる(画面に返す前に) ----------
_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９￥", "0123456789¥")
# ¥ か「円」の付いた数字(「3300円」「3,300円」「¥3300」「¥ 3,300」)。どちらも付いていない数字(「2時間」「1か所」)は触らない
_YEN_AMOUNT = re.compile(r"(?<![0-9,.])(¥\s?)?(\d{1,3}(?:,\d{3})+|\d+)(?![0-9])(\s?円)?")


def format_yen(text: str) -> str:
    """AI の文の数字と金額の書き方を画面にそろえる:全角の数字を半角に、金額を ¥5,800 の形に。言っている中身は変えない。
    なぜ:セールストークは「３３００円」、競りは「5,800円」、交渉は「¥5,800」と、同じ画面の流れで書き方がばらついていた(2026-12-12 の本物の Gemini)。
    検査(渡していない金額・言ってはいけない言い方)は、この前の文で済ませておく(整えても判定は変わらない)。"""
    text = re.sub(r"(?<=[0-9０-９])，(?=[0-9０-９]{3})", ",", text.translate(_FULLWIDTH_DIGITS))

    def yen(m: re.Match) -> str:
        if not (m.group(1) or m.group(3)):
            return m.group(0)
        return f"¥{int(m.group(2).replace(',', '')):,}"
    return _YEN_AMOUNT.sub(yen, text)


# ---------- 2. 出品禁止物のチェック ----------
def check_rules(text: str) -> str | None:
    low = text.lower()
    for reason, words in PROHIBITED_RULES:
        for w in words:
            if w.lower() in low:
                return f"{reason}(「{w}」が含まれています)"
    return None


def check(title: str, description: str, category: str) -> dict:
    reason = check_rules(f"{title}\n{description}\n{category}")
    if reason:
        return {"ok": False, "reason": reason, "source": "rule"}
    data = _ask_json(
        "あなたはフリマアプリの出品審査担当です。次の出品が禁止出品物(武器・危険物、医薬品、違法薬物、偽ブランド品、"
        "たばこ・酒類、現金・金券、個人情報、生き物、アダルト、盗品が疑われるもの、法律に違反するもの)に当たるかを判定してください。"
        "ふつうの日用品・衣類・本・家電・おもちゃは問題ありません。迷う場合は ok=true とし、理由に注意点を書いてください。\n"
        f"商品名: {title}\n説明: {description}\nカテゴリ: {category}\n"
        '出力は JSON: {"ok": true または false, "reason": "日本語で1文"}', give_up=CHECK_GIVE_UP_SECONDS)
    if data and isinstance(data.get("ok"), bool):
        return {"ok": data["ok"], "reason": str(data.get("reason") or ""), "source": "gemini"}
    # つながっていて遅かった・失敗しただけのときに「未接続」と出していた(最終 BE レビュー 5-10)
    why = "時間内に終わりませんでした" if _gemini() else "未接続"
    return {"ok": True, "reason": f"キーワードの規則では問題は見つかりませんでした(AI の確認は{why})", "source": "fallback"}


# ---------- 3. 価格交渉の手伝い ----------
def acceptance_level(amount: int, price: int, predicted_price: int | None) -> tuple[str, str]:
    """通りやすさを数字の規則で決める(説明できるように Gemini には任せない)。返り値は (high|mid|low, 根拠の文)。"""
    ratio = amount / price
    level = "high" if ratio >= 0.9 else "mid" if ratio >= 0.75 else "low"
    why = f"希望額は出品価格の{round(ratio * 100)}%です"
    if predicted_price:
        if price > predicted_price * 1.15 and amount >= predicted_price * 0.9 and level != "high":
            level = "high" if level == "mid" else "mid"  # 出品価格が相場より高めで、希望額が相場に近い → 一段通りやすい
            why += f"。出品価格は AI の目安(¥{predicted_price:,})より高めで、希望額は目安に近いので通りやすめです"
        elif amount < predicted_price * 0.7:
            level = "low"
            why += f"。AI の目安(¥{predicted_price:,})の7割を下回っています"
        else:
            why += f"。AI の目安は¥{predicted_price:,}です"
    return level, why


def negotiate(title: str, price: int, predicted_price: int | None, amount: int) -> dict:
    level, why = acceptance_level(amount, price, predicted_price)
    data = _ask_json(
        "あなたはフリマアプリで買い手の価格交渉を手伝うアシスタントです。\n"
        f"商品: {title}\n出品価格: {price}円\nAIの適正価格の目安: {predicted_price or '不明'}円\n買い手の希望額: {amount}円\n"
        f"通りやすさの判定(規則で決定済み): {level}({why})\n"
        "次の2つを日本語で書いてください。reply = 買い手が出品者に送る、丁寧で短い値下げのお願い(80字以内。希望額を入れる。"
        "嘘の理由は作らない)。seller_tip = 出品者がこの提案を受けるか判断するための客観的な一言(60字以内)。\n"
        '出力は JSON: {"reply": "...", "seller_tip": "..."}')
    if data and isinstance(data.get("reply"), str) and isinstance(data.get("seller_tip"), str):
        reply, tip, source = data["reply"].strip(), data["seller_tip"].strip(), "gemini"
    else:
        reply = f"はじめまして。こちらの商品を購入したいと考えています。もし可能でしたら、¥{amount:,}にお値下げいただけないでしょうか。ご検討よろしくお願いします。"
        tip = why + "。"
        source = "fallback"
    return {"acceptance": level, "reply": reply, "seller_tip": tip, "predicted_price": predicted_price, "reason": why, "source": source}


# ---------- 4. AI 同士の価格交渉のせりふ ----------
MESSAGE_CHARS = 60        # せりふ 1 つの長さ(Gemini に頼む長さ。定型文もこの中に収める)
MESSAGE_CHARS_LIMIT = 80  # これを超えたら受け取らない。Gemini は字数を正確には数えないので、頼んだ長さより少し長いものまでは通す


# せりふの中の金額:¥ か「円」の付いた数字と、何も付いていない数字(全角の数字・カンマもふくむ)
_AMOUNT = re.compile(r"(?<![0-9０-９,，.])([¥￥]\s?)?([0-9０-９]+(?:[,，][0-9０-９]{3})*)(\s?円)?")


def _tidy(text: str, amount: int) -> str:
    """Gemini のせりふの書き方を、画面と定型文にそろえる(言っている内容は変えない)。
    - 金額は ¥6,500 の形にする(「6500円」「6,500円」「￥6500」→「¥6,500」)。¥ も「円」も付いていない数字は、その往復の金額と同じときだけ直す
    - 文の終わりは「。」にする(「？」「！」を「。」に直し、終わりに「。」が無ければ足す)。回によって「？」と「。」がばらついていた(2026-12-09 本番)"""
    def yen(m: re.Match) -> str:
        n = int(unicodedata.normalize("NFKC", m.group(2)).replace(",", ""))
        return f"¥{n:,}" if m.group(1) or m.group(3) or n == amount else m.group(0)
    text = re.sub(r"[?？!！。]+", "。", _AMOUNT.sub(yen, text.strip()))
    return text if text.endswith("。") else text + "。"


def _mentions(text: str, amount: int) -> bool:
    """文の中にその金額が ¥6,500 の形で入っているか(_tidy を通したあとの文を見る。¥16,500 や ¥6,500,000 は別の金額)。"""
    return re.search(rf"¥{amount:,}(?![\d,])", text) is not None


def _other_amounts(text: str, amount: int) -> list[int]:
    """文の中の 3 桁以上の数字のうち、その往復の金額でないもの(_tidy を通したあとの文を見る)。
    「本当は¥3,500まで考えていますが、¥2,700でどうですか」のように、ほかの金額が混ざったせりふを弾くため(BE レビュー指摘 9)。
    規則が決めた金額以外は、作り話の「限度」に読めてしまう。"""
    out = []
    for m in _AMOUNT.finditer(text):
        n = int(unicodedata.normalize("NFKC", m.group(2)).replace(",", "").replace("，", ""))
        if len(str(n)) >= 3 and n != amount:
            out.append(n)
    return out


def _says(text: str, words: tuple[str, ...]) -> bool:
    """文の中に、その言い方のどれかが入っているか(半角カナ・全角の英数字は、直してから見る)。"""
    plain = unicodedata.normalize("NFKC", text)
    return any(w in plain for w in words)


def _moved(rounds: list[dict]) -> list[tuple[bool, bool]]:
    """各往復で、買い手・売り手が前の往復から金額を動かしたか。1 往復目は、どちらも「動いた」とする(くらべる往復が無い)。
    動かなかった = 限度に達していて動けなかった(規則は、限度に達していない限り毎往復かならず動かす。negotiation_rule)。
    せりふは、この「動いた / 動けない」と、最後の往復の「合意 / 不成立」で分ける。"""
    out = [(True, True)]
    for before, now in zip(rounds, rounds[1:]):
        out.append((now["buyer_offer"] != before["buyer_offer"], now["seller_ask"] != before["seller_ask"]))
    return out


def _buyer_goes_up_later(rounds: list[dict], i: int) -> bool:
    """i 番目の往復のあとで、買い手の提示がそれより高くなるか。
    買い手の AI は、上限そのものを自分からは出さず、その手前(上限より安い、いちばん高い 100 円単位)で止まる(negotiation_rule)。
    そこで同じ金額をくり返したあと、最後の往復で規則がそれより高い合意額を決めることがある(上限が 300 円以下の買い手だけ)。
    そのときは、くり返した往復で「これ以上は難しいです」と言わせない(言ったあとで上がると、嘘になる。売り手の「難しい」と同じ)。"""
    return any(later["buyer_offer"] > rounds[i]["buyer_offer"] for later in rounds[i + 1:])


STEP_WORD = "歩み寄"   # 金額を動かしていない側のせりふに、この言葉が入っていてはいけない(「もう少し歩み寄って」と言いながら同じ金額を出さない)

# 自分の限度(売り手はどこまで下げられるか、買い手はいくらまで出せるか)を言う・ほのめかす言い方。Gemini のせりふに入っていたら使わない。
# 2026-12-09 の本番で、売り手の AI が「6500円まで下げられますが、残念ですが今回は見送ります。」と言った。本当の最低価格はもっと低く
# (同じ商品が ¥6,200 で合意した)、嘘だった。それまでの検査は「難しい」しか見ていなかったので、すり抜けた。
# 一覧は、本番で出たふつうのせりふ(残りの 15 本)を弾かない範囲にしてある(tests/test_auto_negotiation.py の PROD_LINES)。
HOLD_WORDS = ("難しい", "厳しい", "これ以上")  # 「これ以上は難しいです」の仲間。買い手は、限度に着いて動けない往復でだけ言ってよい
_LIMIT_WORDS = ("限界", "限度", "精一杯", "精いっぱい", "せいいっぱい", "ギリギリ", "ぎりぎり", "最大限", "できる限り", "可能な限り",
                "ここまで", "までなら", "までしか", "までが", "までで",
                # 2026-12-12 の本物の Gemini(キャラ付き)で、動いた往復に出た「限度の近く」を匂わせる言い方
                # (「¥2,700まで奮発するわ。これで手を打ってえな」「全力を尽くして¥3,400に上げます」)
                "奮発", "全力", "手を打", "目一杯", "めいっぱい", "ありったけ", "出し切",
                # BE レビュー指摘 9 が見つけた言いかえ(「¥2,700がマックスです」「もう出されへんで」「¥2,700が最終提示です」「なけなしの¥2,700」)
                "マックス", "MAX", "Max", "max", "最終", "天井", "いっぱいいっぱい", "財布", "出されへん", "出せへん", "なけなし")
# 売り手:どの往復でも言わない。「下げられ」は「◯◯まで下げられます」「これ以上は下げられません」の両方に当たる
SELLER_LIMIT_WORDS = HOLD_WORDS + _LIMIT_WORDS + ("下限", "最低", "底値", "下げられ", "値下げでき", "値引きでき", "安くでき",
                                                 "止められ", "頑張れ", "原価")
# 買い手:どの往復でも言わない(「予算は◯◯まで」「◯◯が上限」)
BUYER_LIMIT_WORDS = _LIMIT_WORDS + ("上限", "予算", "最高で")
# 買い手:限度(上限の手前)に着いて動けず、そのあとも上がらない往復でだけ言ってよい(「これ以上は出せません」もここ)
BUYER_HOLD_WORDS = HOLD_WORDS + ("出せ", "上げられ", "払え")

# 金額のすぐ後ろに「まで」「より下」「以下」など、その金額を境目にする言い方(「¥21,600まで出すから」「¥23,700まで上げてみますね」
# 「¥27,600まで下げて」「2万円まで」「¥27,600より下は」「¥27,600以下には」)。
# 2026-12-12 の本物の Gemini(キャラ付き)が、金額を動かした往復でこう書いて検査を通った。「¥◯◯まで」は、その金額が自分の限度だと読めるので、
# 売り手・買い手のどちらも、どの往復でも使わない。言葉の一覧(「まで出す」など)にしないのは、動詞の言いかえ(出す・払う・上げる・粘る…)を
# 数えきれないため。金額のすぐ後ろだけを見るので、「¥28,600に下げて」「上げて¥4,000で」「前回より高い¥4,000で」のようなふつうの申し出は弾かない
# (「より高」「より安」「無理」を言葉の一覧に入れると「前回より安く¥4,500で」まで弾いた。Codex のレビュー)。
# ¥ も「円」も無い 3 桁以上の数字も見る(_tidy はその往復の金額と同じ数字だけを ¥ の形に直し、ほかの数字は _other_amounts が弾く)
_AMOUNT_UP_TO = re.compile(r"(?:¥\s?[0-9][0-9,]*|[0-9][0-9,.]*\s*万?\s*円|万\s*円?|千\s*円?|[0-9][0-9,]{2,})\s*"
                           r"(?:まで|迄|より(?:下|安|上|高)|以下|以上|未満)")


def _says_limit(text: str, words: tuple[str, ...]) -> bool:
    """限度を言う・ほのめかす言い方が入っているか:言葉の一覧(words)か、金額のすぐ後ろの「まで」「より下」など(_AMOUNT_UP_TO)。"""
    return _says(text, words) or _AMOUNT_UP_TO.search(unicodedata.normalize("NFKC", text)) is not None


# 「間を取って」:直前の両者の提示額の真ん中でなければ使わない(本物の Gemini が、真ん中でない金額に「間を取って」と付けた)
MIDDLE_WORDS = ("間を取", "間をと", "あいだを取", "あいだをと", "中間", "真ん中", "折半")
MIDDLE_TOLERANCE = 50  # 100 円単位の 2 つの金額の真ん中は 50 円単位。100 円単位に丸めた差まで許す


def _middle_ok(rounds: list[dict], i: int, side: str) -> bool:
    """i 番目の往復のその側(buyer / seller)の金額が、直前の両者の提示額の真ん中(丸めの差まで)か。
    会話の順は「買い手 → 売り手」:売り手の直前は、前の往復の売り手と、この往復の買い手。買い手の直前は、前の往復の 2 人。
    1 往復目は「直前の両者」がそろわないので、どちらの側もいつも False。"""
    if side == "seller":
        if i == 0:  # 売り手の最初の提示の前には、買い手の提示しか無い
            return False
        a, b, amount = rounds[i - 1]["seller_ask"], rounds[i]["buyer_offer"], rounds[i]["seller_ask"]
    else:
        if i == 0:
            return False
        a, b, amount = rounds[i - 1]["buyer_offer"], rounds[i - 1]["seller_ask"], rounds[i]["buyer_offer"]
    return abs(amount - (a + b) / 2) <= MIDDLE_TOLERANCE


def _decline_line(seller_ask: int) -> str:
    """不成立で終わる最後の往復の、売り手のせりふ。Gemini には書かせず、いつもこの文にする(negotiation_messages)。"""
    return f"残念ですが、¥{seller_ask:,}でも折り合いませんでしたので、今回は見送ります。"


def _valid_messages(data: dict | None, rounds: list[dict], agreed_price: int | None) -> list[dict] | None:
    """Gemini の返事が頼んだ形か。往復の数が合い、どのせりふも短く、その往復の金額が入っていれば、せりふの一覧を返す。
    1 つでも合わなければ None(全体を定型文にする。金額は規則で決めたものなので、違う金額のせりふは出さない)。
    せりふは、金額の書き方と文の終わりをそろえてから見る(_tidy)。次のどれかに当たっても None:
    - 前の往復と同じ金額を出した側のせりふに「歩み寄」が入っている(動いていないのに歩み寄ったとは言わせない)
    - 売り手のせりふに、自分がどこまで下げられるかを言う・ほのめかす言い方が入っている(SELLER_LIMIT_WORDS。どの往復でも。
      「これ以上は難しい」と言ったあとで、最後の往復で下げて合意することがある。「◯◯まで下げられます」は、本当の最低価格と違えば嘘になる)
    - 買い手のせりふに、自分がいくらまで出せるかを言う・ほのめかす言い方が入っている(BUYER_LIMIT_WORDS。どの往復でも)
    - どちらかのせりふで、金額のすぐ後ろに「まで」が付いている(_AMOUNT_UP_TO。「¥21,600まで出すから」。どの往復でも)
    - 買い手のせりふに「これ以上は難しい」の仲間(BUYER_HOLD_WORDS)が入っている。ただし、限度に着いて同じ金額をくり返し、
      そのあとも金額が上がらない往復だけは通す(_buyer_goes_up_later)
    - 「間を取って」の仲間(MIDDLE_WORDS)が、直前の両者の提示額の真ん中でない金額に付いている(_middle_ok)
    - その往復の金額のほかに、3 桁以上の数字が入っている(_other_amounts)
    不成立で終わる最後の往復の売り手のせりふは、Gemini の返事を見ずに、決まった文(_decline_line)にする。"""
    got = (data or {}).get("rounds")
    if not isinstance(got, list) or len(got) != len(rounds):
        return None
    out = []
    for i, (r, m, (buyer_moved, seller_moved)) in enumerate(zip(rounds, got, _moved(rounds))):
        if not isinstance(m, dict):
            return None
        declines = agreed_price is None and i == len(rounds) - 1
        buyer, seller = m.get("buyer_message"), _decline_line(r["seller_ask"]) if declines else m.get("seller_message")
        if not (isinstance(buyer, str) and isinstance(seller, str)):
            return None
        buyer, seller = _tidy(buyer, r["buyer_offer"]), _tidy(seller, r["seller_ask"])
        if not (len(buyer) <= MESSAGE_CHARS_LIMIT and len(seller) <= MESSAGE_CHARS_LIMIT):
            return None
        if not (_mentions(buyer, r["buyer_offer"]) and _mentions(seller, r["seller_ask"])):
            return None
        if _other_amounts(buyer, r["buyer_offer"]) or _other_amounts(seller, r["seller_ask"]):
            return None
        if (not buyer_moved and STEP_WORD in buyer) or (not seller_moved and STEP_WORD in seller):
            return None
        if _says_limit(seller, SELLER_LIMIT_WORDS) or _says_limit(buyer, BUYER_LIMIT_WORDS):
            return None
        if _says(buyer, BUYER_HOLD_WORDS) and (buyer_moved or _buyer_goes_up_later(rounds, i)):
            return None
        if (_says(buyer, MIDDLE_WORDS) and not _middle_ok(rounds, i, "buyer")) or \
                (_says(seller, MIDDLE_WORDS) and not _middle_ok(rounds, i, "seller")):
            return None
        out.append({"buyer_message": buyer, "seller_message": seller})
    return out


# ---------- 4-2. 買い手 AI のキャラ(口調だけを変える) ----------
# どのキャラでも、金額と結果は同じ規則(negotiation_rule)が決める。キャラは Gemini のせりふと定型文の「買い手の口調」にだけ使い、
# 規則には渡さない(auto_negotiation.run)。売り手のせりふ・限度を言わせない検査(_valid_messages)は、どのキャラでも同じ。
STANDARD = "standard"
PERSONAS = {STANDARD: "標準(おまかせ)", "osaka": "大阪のおばちゃん", "butler": "ていねいな執事", "direct": "熱血マニア",
            "kyoto": "京都のはんなり女将", "edokko": "江戸っ子の大将", "samurai": "義理堅い武士", "gyaru": "元気なギャル",
            "analyst": "冷静なアナリスト", "neko": "のんびり猫"}
# Gemini に伝える口調。standard は口調の指示を足さない(プロンプトは今までと 1 字も変わらない)
_PERSONA_TONE = {
    "osaka": "陽気で人懐っこい関西弁の大阪のおばちゃん。押しは強いが感じよく値切る(例「ほな、もう一声まけてえな」)",
    "butler": "礼儀正しく上品な執事の口調(例「恐れ入ります。◯◯にてお譲りいただけますと幸いでございます」)",
    "direct": "短く情熱的な熱血マニア。その商品を本気で欲しい気持ちが伝わる口調(例「これずっと探してたんです」)",
    # 2026-12-12 に 6 種を足した。実在の人物・既存作品のキャラに寄せず、下品・差別的な言い方をさせない
    "kyoto": "やわらかく上品な京ことばの、はんなりした旅館の女将。おっとり丁寧に相談する(例「ほな、こちらでいかがどすやろ」)",
    "edokko": "威勢がよく気っ風のいい、べらんめえ口調の江戸っ子の大将。乱暴・下品な言葉は使わない(例「そんなら、これでどうでい」)",
    "samurai": "義理堅く礼儀正しい武士の口調。語尾は「〜でござる」「〜でござろう」(例「この値にていかがでござろう」)",
    "gyaru": "明るく元気なギャルの若者言葉(「めっちゃ」「〜かな〜」「〜だよ」など)。親しみやすく、相手に失礼にならない範囲で(例「これめっちゃいい感じ、どうかな〜」)",
    # 本物の Gemini が「市場相場を分析し」「市場データを考慮し」と、渡していない根拠を作った(2026-12-12)ので、根拠の範囲を書く
    "analyst": "冷静なアナリスト。感情を交えず、提示額と前の往復からの動きだけを根拠に淡々と話す。相場・市場データ・分析結果など、"
               "ここに書いていない根拠は持ち出さない(例「前回から上げて、この額を提案します」)",
    "neko": "のんびりした猫。どのせりふも語尾に「にゃ」を付ける、ゆるくかわいい口調(例「これで譲ってほしいにゃ」)",
}


def normalize_persona(value) -> str:
    """知らない値・文字列でない値は standard にする(キャラは PERSONAS の 10 種で固定)。"""
    return value if isinstance(value, str) and value in PERSONAS else STANDARD


# 定型文の買い手のせりふ。往復で起きたこと(_buyer_kind)ごとに 1 文。{o} はその往復の買い手の提示額(¥4,500 の形)。
# standard は、キャラを足す前の文そのまま。どのキャラの文も、Gemini のせりふにかける検査(_valid_messages)を通る:
# 上限を言う・ほのめかす言い方(BUYER_LIMIT_WORDS)を入れない。「これ以上」「難しい」「出せ」(BUYER_HOLD_WORDS)は held / held_again だけ。
# 「歩み寄」は使わない。「円」「？」「！」は使わず、文は「。」で終える。60 字以内(MESSAGE_CHARS)
_BUYER_LINES = {
    STANDARD: {
        "first": "はじめまして。{o}でお譲りいただけないでしょうか。",
        "hold_rises": "{o}でお願いできればと思います。",
        "hold_rises_again": "引き続き、{o}でお願いできればと思います。",
        "held": "{o}でお願いできればと思います。これ以上は難しいです。",
        "held_again": "申し訳ありません。{o}から、これ以上は難しいです。",
        "meets": "それでは、{o}でお願いします。",
        "agreed": "{o}でいかがでしょうか。ご検討をお願いします。",
        "last": "最後に、{o}ではいかがでしょうか。",
        "second": "では、{o}ではいかがでしょうか。",
        "raise": "もう少し上げて、{o}ではいかがでしょうか。",
    },
    "osaka": {
        "first": "こんにちは〜。これええなあ、{o}でどないやろ。",
        "hold_rises": "{o}でなんとか頼むわ。",
        "hold_rises_again": "まだまだ、{o}で頼むわ。",
        "held": "{o}で頼むわ。これ以上はほんまに難しいねん。",
        "held_again": "かんにんな。{o}から、これ以上は難しいわ。",
        "meets": "よっしゃ、{o}で買わせてもらうわ。",
        "agreed": "{o}でどうやろ。ええ返事待ってるで。",
        "last": "ほな最後や、{o}でどないやろ。",
        "second": "ほな、{o}でどうやろ。もう一声まけてえな。",
        "raise": "しゃあないなあ、ちょっと上げて{o}でどうや。",
    },
    "butler": {
        "first": "お初にお目にかかります。{o}にてお譲りいただけますと幸いでございます。",
        "hold_rises": "{o}にて、お願い申し上げます。",
        "hold_rises_again": "重ねて、{o}にてお願い申し上げます。",
        "held": "{o}にてお願い申し上げます。これ以上は控えさせていただきます。",
        "held_again": "誠に恐縮ですが、{o}から、これ以上は難しゅうございます。",
        "meets": "かしこまりました。{o}にて頂戴いたします。",
        "agreed": "{o}にて、ご検討のほどお願い申し上げます。",
        "last": "最後のご相談でございます。{o}ではいかがでございましょう。",
        "second": "恐れ入ります。{o}ではいかがでございましょう。",
        "raise": "僭越ながら少々上げまして、{o}ではいかがでございましょう。",
    },
    "direct": {
        "first": "これずっと探してたんです。{o}でお願いします。",
        "hold_rises": "{o}で、どうかお願いします。",
        "hold_rises_again": "変わらず、{o}でお願いします。",
        "held": "{o}でお願いします。悔しいけど、これ以上は難しいです。",
        "held_again": "本当に悔しいです。{o}から、これ以上は難しいです。",
        "meets": "決めました。{o}で買います。",
        "agreed": "{o}でどうですか。大事に使います。",
        "last": "最後の勝負です。{o}でどうですか。",
        "second": "本気です。{o}でどうですか。",
        "raise": "熱意を上乗せして、{o}でどうですか。",
    },
    "kyoto": {
        "first": "おおきに。ええお品どすなあ、{o}でお譲りいただけしまへんやろか。",
        "hold_rises": "{o}で、よろしゅうお頼みします。",
        "hold_rises_again": "重ねてになりますけど、{o}でお頼みします。",
        "held": "{o}でお頼みします。これ以上は、ほんまに難しおす。",
        "held_again": "えらいすんまへん。{o}から、これ以上は難しおす。",
        "meets": "ほな、{o}で頂戴しますえ。",
        "agreed": "{o}でいかがどすやろ。ええお返事、お待ちしてます。",
        "last": "これで最後のお願いどす。{o}でいかがどすやろ。",
        "second": "ほな、{o}ではいかがどすやろ。",
        "raise": "少し上げさしてもろて、{o}でいかがどすやろ。",
    },
    "edokko": {
        "first": "よっ、いい品じゃねえか。{o}で譲ってくんな。",
        "hold_rises": "{o}で頼まあ。",
        "hold_rises_again": "変わらず、{o}で頼まあ。",
        "held": "{o}で頼む。これ以上はどうにも難しいや。",
        "held_again": "すまねえな。{o}から、これ以上は難しいんでい。",
        "meets": "よし決めた。{o}で買わせてもらうぜ。",
        "agreed": "{o}でどうでい。気持ちよく頼むぜ。",
        "last": "最後のひと声だ。{o}でどうでい。",
        "second": "そんなら、{o}でどうでい。",
        "raise": "ちょいと上げて、{o}でどうでい。",
    },
    "samurai": {
        "first": "お初にお目にかかる。{o}にてお譲りいただけぬでござろうか。",
        "hold_rises": "{o}にて、お頼み申す。",
        "hold_rises_again": "重ねて、{o}にてお頼み申す。",
        "held": "{o}にてお頼み申す。これ以上は難しいでござる。",
        "held_again": "かたじけない。{o}から、これ以上は難しいでござる。",
        "meets": "承知つかまつった。{o}にて買い受けるでござる。",
        "agreed": "{o}にていかがでござろう。約束は必ず守るでござる。",
        "last": "これが最後の願いでござる。{o}にていかがでござろう。",
        "second": "では、{o}にていかがでござろう。",
        "raise": "少し上げて、{o}にていかがでござろう。",
    },
    "gyaru": {
        "first": "はじめまして〜。これめっちゃいい感じ、{o}でお願いしたいな〜。",
        "hold_rises": "{o}でお願いしたいな〜。",
        "hold_rises_again": "やっぱ、{o}でお願いしたいな〜。",
        "held": "{o}でお願い。ごめん、これ以上はマジで難しいの。",
        "held_again": "ほんとごめんね。{o}から、これ以上は難しいんだ〜。",
        "meets": "決めた〜。{o}で買っちゃう。",
        "agreed": "{o}でどうかな。大事に使うね〜。",
        "last": "ラストのお願い。{o}でどうかな〜。",
        "second": "じゃあ、{o}でどうかな〜。",
        "raise": "ちょっと上げて、{o}でどうかな〜。",
    },
    "analyst": {
        "first": "はじめまして。条件を整理し、{o}でご提案します。",
        "hold_rises": "前回と同条件、{o}でお願いします。",
        "hold_rises_again": "引き続き同条件、{o}でお願いします。",
        "held": "{o}で据え置きます。これ以上は難しいと判断します。",
        "held_again": "結論は変わりません。{o}から、これ以上は難しいです。",
        "meets": "合理的と判断します。{o}で購入します。",
        "agreed": "{o}で提案します。双方にとって妥当な水準です。",
        "last": "最後の提案です。{o}でいかがでしょうか。",
        "second": "差を見直し、{o}でいかがでしょうか。",
        "raise": "提示を上げて差を縮めます。{o}でいかがでしょうか。",
    },
    "neko": {
        "first": "こんにちはにゃ。{o}で譲ってほしいにゃ。",
        "hold_rises": "{o}でお願いしたいにゃ。",
        "hold_rises_again": "やっぱり、{o}でお願いしたいにゃ。",
        "held": "{o}でお願いにゃ。これ以上は難しいにゃ。",
        "held_again": "ごめんにゃ。{o}から、これ以上は難しいにゃ。",
        "meets": "決めたにゃ。{o}で買うにゃ。",
        "agreed": "{o}でどうかにゃ。大事にするにゃ。",
        "last": "最後のお願いにゃ。{o}でどうかにゃ。",
        "second": "じゃあ、{o}でどうかにゃ。",
        "raise": "ちょっと上げて、{o}でどうかにゃ。",
    },
}


def _buyer_kind(rounds: list[dict], moved: list[tuple[bool, bool]], i: int, agreed_price: int | None) -> str:
    """i 番目の往復で買い手に起きたこと(定型文の選び方)。キャラを足す前の _fallback_messages の if 文の順のまま。"""
    r, buyer_moved = rounds[i], moved[i][0]
    first, last = i == 0, i == len(rounds) - 1
    agreed = last and agreed_price is not None
    if first:
        return "first"
    if not buyer_moved and _buyer_goes_up_later(rounds, i):  # 限度に着いているが、最後の往復で規則がもっと高い金額を決める
        return "hold_rises" if moved[i - 1][0] else "hold_rises_again"
    if not buyer_moved:  # 限度(上限の手前)に達していて、上げられない(2 回続くときは、同じ文をくり返さない)
        return "held" if moved[i - 1][0] else "held_again"
    if agreed and r["buyer_offer"] == rounds[i - 1]["seller_ask"]:  # 売り手が前の往復に出していた金額まで上げて、買う
        return "meets"
    if agreed:
        return "agreed"
    if last:
        return "last"
    return "second" if i == 1 else "raise"


def _fallback_messages(rounds: list[dict], agreed_price: int | None, persona: str = STANDARD) -> list[dict]:
    """Gemini が使えないときの定型のせりふ。同じ入力なら必ず同じ文になる。
    persona は買い手の口調だけを変える(_BUYER_LINES)。売り手のせりふと、どの往復でどの文を選ぶかは、どのキャラでも同じ。
    せりふは 4 つに分ける:動いた(歩み寄る言い方)/動けない(同じ金額をもう一度お願いする)/合意(受ける)/不成立(見送る)。
    2026-12-07 の夜までは、往復の番号だけで文を決めていたので、同じ金額をくり返しながら「もう少し歩み寄って」と言っていた。

    売り手には、「これ以上のお値下げは難しいです」のような、その金額が限界だという言い方をさせない。
    売り手の AI が同じ金額をくり返すときの金額は「自分から見せる下限」で、本当の最低価格ではない(最低価格そのものは見せない)。
    最後の往復の金額は規則が決めるので、その下限より安い金額で合意することがある。限界だと言わせると、それが嘘になる
    (はじめは言わせていて、合意の 5〜12% でそうなった。PMさんが記録を読んで見つけた)。
    買い手が同じ金額をくり返すのは、上限の手前(上限より安い、いちばん高い 100 円単位。上限そのものは出さない)に着いたとき。
    そのあとで金額が上がらないなら「これ以上は難しいです」と言ってよい。上がるのは、上限が 300 円以下の買い手が、最後の往復で
    規則の決めた金額で合意するときだけ。そのときは売り手と同じく、同じ金額をもう一度お願いするだけにする(_buyer_goes_up_later)。
    金額を動かした往復では、どちらにも、その金額が限度だと分かる言い方はさせない。
    定型文は、Gemini のせりふにかける検査(_valid_messages)をそのまま通る(テストで確かめている)。"""
    out = []
    moved = _moved(rounds)
    lines = _BUYER_LINES[normalize_persona(persona)]
    for i, (r, (buyer_moved, seller_moved)) in enumerate(zip(rounds, moved)):
        first, last = i == 0, i == len(rounds) - 1
        agreed = last and agreed_price is not None
        buyer_offer, seller_ask = f"¥{r['buyer_offer']:,}", f"¥{r['seller_ask']:,}"
        buyer = lines[_buyer_kind(rounds, moved, i, agreed_price)].format(o=buyer_offer)

        if agreed:
            # 合意した往復は、買い手の提示と売り手の提示が同じ金額(規則がそう記録する):買い手が出した金額を、売り手がそのまま受ける。
            # 売り手が出すはずだった金額は記録に無いので、せりふにも出てこない
            if first or not seller_moved or r["round"] < negotiation_rule.ROUNDS:
                # 買い手が売り手の出していた金額まで上げた、または、最後より前の往復で買い手の提示が売り手の出すはずの金額に届いた
                seller = f"ありがとうございます。{seller_ask}でお譲りします。"
            elif not moved[i - 1][1]:  # 前の往復で同じ金額をくり返していた売り手が、最後の往復で下げて受ける
                seller = f"わかりました。最後ですので、{seller_ask}でお譲りします。"
            else:
                seller = f"わかりました。{seller_ask}でお譲りします。"
        elif last:
            seller = _decline_line(r["seller_ask"])
        elif first:
            seller = f"ご提案ありがとうございます。{seller_ask}でいかがでしょうか。"
        elif not seller_moved:  # 自分から見せる下限に着いていて、下げない。限界だとは言わない(2 回続くときは、同じ文をくり返さない)
            seller = (f"{seller_ask}でお願いできればと思います。" if moved[i - 1][1]
                      else f"引き続き、{seller_ask}でお願いできればと思います。")
        elif i == 1:
            seller = f"もう少し歩み寄って、{seller_ask}ではいかがでしょうか。"
        else:
            seller = f"さらにお値下げして、{seller_ask}ではいかがでしょうか。"
        out.append({"buyer_message": buyer, "seller_message": seller})
    return out


def fixed_negotiation_messages(rounds: list[dict], agreed_price: int | None) -> list[dict]:
    """Gemini を呼ばずに、定型のせりふだけを返す(規則の試し台用。source はいつも "fallback")。"""
    return _fallback_messages(rounds, agreed_price)


# せりふを書く Gemini に渡す項目の名前(画面の「Gemini に渡すもの・渡さないもの」に、そのまま出る)。
# プロンプトの材料は、_negotiation_material() がこの名前を付けて作る。材料を足したら、名前もここに足す
# (足し忘れると tests/test_auto_negotiation.py の test_ai_inputs_list_is_what_the_prompt_is_made_of が落ちる)
GIVEN_TITLE = "商品名"
GIVEN_OFFERS = "各往復の提示額"
GIVEN_MOVED = "前の往復から金額を動かしたか(動かせない場合も)"
GIVEN_RESULT = "結果(合意額か、不成立か)"
# 渡さない項目。negotiation_messages() は、この 2 つを引数で受け取らない。
# 意味するのは「限度額としては渡していない」まで。Gemini は提示額と「動けない」の印を受け取るので、限度額を推測できる可能性はある
# (画面にも「知らない」「聞き出されても答えられない」とは書かない。2026-12-09 のレビュー)
NEGOTIATION_WITHHELD = ("売り手の最低価格", "買い手の上限")


def _negotiation_material(title: str, rounds: list[dict], agreed_price: int | None) -> list[tuple[tuple[str, ...], str]]:
    """Gemini に渡す材料。(項目の名前, プロンプトに入れる文)を、プロンプトに並べる順で返す。プロンプトの材料は、これで全部
    (ほかの部分は書き方の指示。指示の中の金額は、ここにある提示額から作る)。
    各往復の行は、提示額と「前の往復から動かしたか」を 1 行に書くので、名前を 2 つ付ける。"""
    lines = []
    for i, (r, (buyer_moved, seller_moved)) in enumerate(zip(rounds, _moved(rounds))):
        first = r is rounds[0]
        buyer_note = ("" if first else "(前の往復より上げた)" if buyer_moved
                      else "(前の往復と同じ)" if _buyer_goes_up_later(rounds, i) else "(前の往復と同じ。動けない)")
        seller_note = "" if first else "(前の往復より下げた)" if seller_moved else "(前の往復と同じ)"
        lines.append(f"{r['round']}往復目: 買い手の提示 ¥{r['buyer_offer']:,}{buyer_note} / 売り手の提示 ¥{r['seller_ask']:,}{seller_note}")
    ending = f"{len(rounds)}往復目に ¥{agreed_price:,}で合意" if agreed_price is not None else "合意できずに終了"
    return [((GIVEN_TITLE,), f"商品: {title}"),
            ((GIVEN_OFFERS, GIVEN_MOVED), "\n".join(lines)),
            ((GIVEN_RESULT,), f"結果: {ending}")]


def negotiation_inputs() -> dict:
    """せりふを書く Gemini に渡す項目と、渡さない項目の名前(交渉の結果といっしょに返して、画面に出す)。
    入れるのは項目の名前だけ。金額(最低価格・上限・提示額)は入れないので、だれに返しても同じ内容になる。
    渡す項目は、プロンプトを作る所(_negotiation_material)が使っている名前そのもの。画面に決め打ちで書くと、
    プロンプトを変えたときに画面が嘘になるので、ここから返す。"""
    return {"given": [GIVEN_TITLE, GIVEN_OFFERS, GIVEN_MOVED, GIVEN_RESULT], "withheld": list(NEGOTIATION_WITHHELD)}


def negotiation_messages(title: str, rounds: list[dict], outcome: str, agreed_price: int | None) -> tuple[list[dict], str]:
    """標準(standard)の口調でせりふを書く。キャラを足す前からある入口で、プロンプト・定型文・返り値は今までと同じ。"""
    return persona_negotiation_messages(title, rounds, outcome, agreed_price, STANDARD)


def _persona_tone(persona: str) -> str:
    """キャラの口調の指示(プロンプトに足す文)。standard は空文字(プロンプトに何も足さない)。"""
    tone = _PERSONA_TONE.get(normalize_persona(persona))
    if not tone:
        return ""
    return (f"buyer_message(買い手のAIのせりふ)だけは、次の口調で書く:{tone}。seller_message は今までどおり丁寧に書く。"
            "口調を変えても、ここに書いた条件(金額の書き方・文の終わり・限度を言わない など)はすべて守る。")


def persona_negotiation_messages(title: str, rounds: list[dict], outcome: str, agreed_price: int | None,
                                 persona: str) -> tuple[list[dict], str]:
    """AI 同士の価格交渉の、各往復のせりふを書く。返り値は ([{"buyer_message", "seller_message"}, ...], "gemini" | "fallback")。

    - 金額と結果は規則(negotiation_rule)で決まっている。Gemini はそれを言葉にするだけ。
    - Gemini を呼ぶのは、会話全体で 1 回(往復ごとに呼ぶと 4 倍の時間と料金がかかり、前後のせりふもつながらない)。
    - Gemini に渡すのは、商品名と各往復の金額、それぞれの AI が前の往復から金額を動かしたかどうか、結果だけ(_negotiation_material)。
      売り手の最低価格・買い手の上限を「限度額」としては渡さない(渡していない言葉は、せりふに出てこない)。
      渡す項目の名前は、交渉の結果といっしょに画面へ返す(negotiation_inputs)。
    - 不成立で終わる最後の往復の売り手のせりふだけは、Gemini に書かせず、いつも決まった文(_decline_line)にする。source が "gemini" でも同じ。
      交渉を終える文は「◯◯円まで下げられますが」のように限界を言いやすく(2026-12-09 の本番でそう言った)、言う中身は金額と見送ることだけで
      決まっているので、Gemini に任せる意味が無い。
    - 金額の書き方(¥6,500)と文の終わり(。)は、Gemini に指示したうえで、返事もそろえ直す(_tidy)。
    - Gemini を待つのは NEGOTIATION_GIVE_UP_SECONDS(10 秒)まで。過ぎたら定型のせりふにする(source は "fallback"。金額と結果は同じ)。
    - persona(キャラ)は、買い手のせりふの口調だけを変える(プロンプトに口調の指示を 1 文足す・定型文を差し替える)。
      金額・結果は引数で決まっていて、persona は規則に渡らない。検査(_valid_messages)はどのキャラでも同じ。
    """
    material = _negotiation_material(title, rounds, agreed_price)
    # 合意した往復は、買い手の提示と売り手の提示が同じ金額(規則がそう記録する):買い手が合意額を出し、売り手が受ける
    accepts = ("最後の往復は、買い手が出した金額を売り手がそのまま受ける流れにする(売り手は同じ金額を「提案」し直さず、その金額でお譲りすると答える)。"
               if agreed_price is not None and rounds[-1]["buyer_offer"] == rounds[-1]["seller_ask"] else "")
    declines = (f"最後の往復の seller_message は、次の文をそのまま書く:「{_decline_line(rounds[-1]['seller_ask'])}」"
                if agreed_price is None else "")
    data = _ask_json(
        "あなたは、フリマアプリで買い手のAIと売り手のAIが価格交渉をする会話の、せりふを書く係です。"
        "金額と結果はすでに決まっていて、変えてはいけません。\n"
        + "\n".join(text for _, text in material) + "\n"
        "各往復について、buyer_message(買い手のAIのせりふ)と seller_message(売り手のAIのせりふ)を日本語で書いてください。\n"
        f"条件:丁寧で短く、それぞれ{MESSAGE_CHARS}字以内。buyer_message にはその往復の買い手の提示額を、"
        "seller_message にはその往復の売り手の提示額を必ず入れる。"
        f"金額は、上の書き方のとおり「¥{rounds[0]['buyer_offer']:,}」の形(¥ と 3 桁ごとのカンマ)で書く。「◯◯円」とは書かない。"
        "文の終わりは、どのせりふも「。」にする。「？」「！」は使わない(問いかけも「〜いかがでしょうか。」のように「。」で終える)。"
        "1 つのせりふの中で「〜ですが、〜ですが、」のように「が、」を 2 回続けない。"
        "最後の往復のせりふは結果に合わせる。" + accepts + declines + _persona_tone(persona) +
        "「前の往復より上げた」「前の往復より下げた」と書かれた側は、金額を動かして歩み寄ったことが分かる言い方にする。"
        "「前の往復より上げた」「前の往復より下げた」と書かれた側のせりふには、「上げて」「下げて」「歩み寄って」のように、"
        "前の往復から金額を動かしたことがはっきり分かる言葉を必ず入れる(金額だけを言うせりふにしない)。"
        "金額のすぐ後ろに「まで」を付けない(「◯◯まで上げます」「◯◯まで出します」「◯◯まで下げます」は、その金額が限度だと読める。"
        "「上げて◯◯でいかがでしょうか」「◯◯に下げて」のように書く)。"
        "「奮発」「全力」「手を打って」「目一杯」のように、その金額が限度の近くだと匂わせる言い方はさせない。"
        "「間を取って」は、その金額が直前の 2 人の提示額のちょうど真ん中のときだけ使う。"
        "「前の往復と同じ」と書かれた側は、同じ金額をもう一度お願いする言い方にする。"
        "その側には「歩み寄って」「もう少し」「さらに」のように、金額を動かしたような言い方をさせない。"
        "売り手のせりふには、どの往復でも、自分がどこまで下げられるかを言う・ほのめかす言い方をさせない"
        "(「◯◯まで下げられます」「ここまでなら」「これが限界です」「これが精一杯です」「ギリギリです」「これ以上は難しいです」"
        "「これ以上は下げられません」など。「難しい」という言葉を使わない)。売り手は、その往復の金額を提示するだけにする。"
        "買い手のせりふにも、自分がいくらまで出せるかを言う・ほのめかす言い方をさせない"
        "(「予算は◯◯までです」「◯◯までしか出せません」「◯◯までなら」「これが精一杯です」など)。"
        "買い手のせりふは、「前の往復と同じ。動けない」と書かれた往復だけ「これ以上は難しいです」と言ってよい。"
        "金額を動かした往復の買い手には、その金額が限界だと分かる言い方をさせない。"
        "「◯◯のつもりでした」のように、相手に出していない金額を明かす言い方はさせない。"
        "上に書かれていない金額や、商品について与えられていないこと(状態・付属品・理由など)は書かない。\n"
        '出力は JSON: {"rounds": [{"round": 1, "buyer_message": "...", "seller_message": "..."}]}',
        give_up=NEGOTIATION_GIVE_UP_SECONDS)
    messages = _valid_messages(data, rounds, agreed_price)
    if messages:
        return messages, "gemini"
    return _fallback_messages(rounds, agreed_price, persona), "fallback"


# ---------- 5. 写真から出品の下書きを作る ----------
_NO_DRAFT = {"title": None, "category": None, "condition": None, "brand": None, "description": None}


def _text_or_none(value, max_chars: int) -> str | None:
    """Gemini の返事の 1 項目を、空でない文字列(出品の入力欄に入る長さ)か None にする。"""
    return value.strip()[:max_chars] if isinstance(value, str) and value.strip() else None


def describe_image(data: bytes, content_type: str, categories: list[str], conditions: list[str]) -> dict:
    """保存してある写真を Gemini に見せて、出品の下書き(商品名・カテゴリ・状態・ブランド・説明文)を作る。

    - カテゴリと状態は、アプリの選択肢(categories / conditions)の中の値だけを通す。それ以外の答えは None にする
      (選択肢に無い値をそのまま画面に入れると、出品の入力欄と合わなくなるため)。
    - Gemini が使えない・答えが形になっていないときは、全部 None で source="fallback"(写真だけでは定型文を作れない)。
    """
    if not _gemini():
        return {**_NO_DRAFT, "source": "fallback"}
    from google.genai import types  # Gemini を使うときだけ読み込む(未設定の環境では要らない)
    answer = _ask_json([
        types.Part.from_bytes(data=data, mime_type=content_type),
        "あなたはフリマアプリの出品を手伝うアシスタントです。この写真の商品について、出品の下書きを作ってください。\n"
        "写真から分かることだけを書く。写真から分からないこと(サイズ・購入時期・付属品・動作確認など)は書かない。\n"
        "title = 商品名(40字以内の日本語。ブランド名や型番が読み取れれば入れる)。\n"
        f"category = 次のどれか 1 つ: {json.dumps(categories, ensure_ascii=False)}。自信がなければ null。\n"
        f"condition = 次のどれか 1 つ(左ほど状態が良い): {json.dumps(conditions, ensure_ascii=False)}。写真から判断できなければ null。\n"
        "brand = ロゴなどから読み取れたブランド名。分からなければ null。\n"
        "description = 説明文(80〜160字の日本語。誇大な表現は使わない)。\n"
        '出力は JSON: {"title": "...", "category": "...", "condition": "...", "brand": "...", "description": "..."}'])
    if not answer:
        return {**_NO_DRAFT, "source": "fallback"}
    title, description = _text_or_none(answer.get("title"), 100), _text_or_none(answer.get("description"), 3000)
    if not title and not description:  # 下書きとして使えるものが何も無い
        return {**_NO_DRAFT, "source": "fallback"}
    category, condition = answer.get("category"), answer.get("condition")
    return {"title": title,
            "category": category if category in categories else None,
            "condition": condition if condition in conditions else None,
            "brand": _text_or_none(answer.get("brand"), 80), "description": description, "source": "gemini"}

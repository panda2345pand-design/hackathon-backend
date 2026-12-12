"""AI ライブ競りの「口」:AI 専属店員のセールストークと、競りの実況・脱落のひとこと(Gemini)。

役割の分担(1対1 の AI 交渉と同じ):
- 誰が勝つか・いくらか → 規則(auction_rule)。Gemini は関わらない。
- せりふ → Gemini。10 秒(セールストークは 5 秒)で返らない・形がおかしい・出してはいけない金額を言った、のどれかなら、キャラ別の定型文に切り替える。
Gemini に渡すのは、画面に出してよい値だけ(商品名・開始価格・各人が降りた価格・落札額・ニックネーム・キャラ・ひとこと)。
勝者の上限と最低落札価格は渡さない(知らない金額は言えない)。それでも言い間違いに備えて、返ってきた文の金額を全部確かめる。
"""
import json
import re
import unicodedata

from app.services.ai import _AMOUNT_UP_TO, _ask_json, check_rules, format_yen
from app.services.ai_clerk import numbers_in

# Gemini を待つ秒数。はじめは 6 秒にしていたが、本物の Gemini(2026-12-12、ローカル)ではセールストークも締めのせりふも
# 7〜10 秒かかり、2 回とも定型文になった(Gemini の文が 1 本も出なかった)。1 対 1 の AI 交渉と同じ 10 秒にそろえる。
# - セールストーク:部屋を作るとき(開催者が準備している間。作成画面のボタンは送信中の表示になる)に 1 回
# - 締めのせりふと実況:全員分を 1 回の問い合わせにまとめてある(generate_auction_lines)。締めた 1 リクエストだけが待ち、
#   その間にほかの人が GET すると status=closing が返る(画面は「締切!AI 代理人が競りの準備をしています…」を出す)
# 裏のスレッドで後から書く案は採らない:Cloud Run はリクエストを返したあと CPU を止めるので、続きが動く保証が無い
GIVE_UP_SECONDS = 10.0
# セールストークだけは 5 秒にする:10 秒待っても実測 4 回とも間に合わなかった(BE レビュー指摘 10)。
# 部屋を作るボタンを長く止めないことを優先し、間に合わなければ定型文ですぐ部屋を作る
PITCH_GIVE_UP_SECONDS = 5.0
# セールストークと実況に入っていたら使わない言葉。
# - 誇張・商品の情報に無い断定(商品名・説明にその言葉があれば通す)。店員(ai_clerk.HYPE_WORDS)と同じ考え方
# - 大画面に出せない話題(だれかの上限・最低落札価格の推測、サクラ、悪口)。BE レビュー指摘 9
PITCH_CLAIM_WORDS = ("大人気", "人気", "極上", "最高品質", "最高級", "激レア", "レア", "希少", "入手困難", "プレミア", "新品同様",
                     "限定", "超美品", "美品", "新品", "未使用", "未開封", "保証", "付属品", "完動", "破格", "絶対")
LINE_NG_WORDS = ("上限", "最低落札", "サクラ", "さくら", "仕込み", "やらせ", "ヤラセ", "貧乏", "ケチ", "死ね", "バカ")
# 落札した人の上限は、だれにも見せない(降りた人は降りた価格が画面に出る)。落札のひとこと・実況で、落札した人が
# もっと出せた・その金額まで出すつもりだった、と読める言い方(2026-12-12。1 対 1 の交渉の「¥◯◯まで出すから」と同じ抜け)。
# 落札のひとことは、金額のすぐ後ろの「まで」(ai._AMOUNT_UP_TO)も見る。実況の「¥◯◯まで競り上がった」はふつうの言い方なので、実況では見ない
# 「全力」は 1 対 1 の交渉の検査(ai.py)と同じく、その金額が限度の近くだと匂わせる言い方として扱う(2026-12-12 の本物の Gemini で
# 「全力で勝ちにいったにゃ!」が落札のひとことに出た)
WINNER_LIMIT_WORDS = ("出せ", "払え", "余裕", "限界", "精一杯", "ギリギリ", "ぎりぎり", "予算", "財布", "まだ上", "まだ出", "まだ払",
                      "全力")
LINE_CHARS, LINE_CHARS_LIMIT = 40, 60
COMMENTARY_CHARS_LIMIT = 80
PITCH_CHARS_LIMIT = 220

PERSONAS = ("standard", "osaka", "butler", "direct", "kyoto", "edokko", "samurai", "gyaru", "analyst", "neko")
PERSONA_LABELS = {"standard": "標準(丁寧なフリマの口調)", "osaka": "大阪のおばちゃん(陽気な関西弁)",
                  "butler": "ていねいな執事(上品な敬語)", "direct": "熱血マニア(短く情熱的)",
                  "kyoto": "京都のはんなり女将(やわらかい京ことば)", "edokko": "江戸っ子の大将(威勢のいいべらんめえ口調。下品にしない)",
                  "samurai": "義理堅い武士(語尾は「〜でござる」)", "gyaru": "元気なギャル(明るい若者言葉)",
                  "analyst": "冷静なアナリスト(淡々と。相場・市場データなど、ここに無い根拠は持ち出さない)", "neko": "のんびり猫(語尾に「にゃ」)"}

# 戦略(攻め・ふつう・控えめ)。キャラ(PERSONAS)とは別の項目で、せりふの演出だけを変える(金額・勝ち負けには使わない)。
# キャラ = だれの声か(口調)、戦略 = どう振る舞うか(強気に出るか、手の内を隠すか)。組み合わせて使う
STRATEGIES = ("aggressive", "normal", "cautious")
DEFAULT_STRATEGY = "normal"
# 戦略は手の内(部屋の GET の参加者一覧にも出さない)。会場のみんなが見る実況では、戦略の名前と言い換えを使わない
# (2026-12-12 の本物の Gemini で「最後は見事な攻めを見せた、ゆい様が」と落札者の戦略を言った)。
# 本人のひとこと(line)は本人が選んだ演出なので見ない
STRATEGY_WORDS = ("攻め", "控えめ", "ひかえめ", "戦略", "作戦", "強気", "弱気", "慎重", "手の内", "様子見", "アグレッシブ")
STRATEGY_LABELS = {
    "aggressive": "攻め(序盤から強気。勝ちに行く宣言や、威勢のいい言い回し)",
    "normal": "ふつう(自然体)",
    "cautious": "控えめ(手の内を見せない。含みを持たせた、静かな言い回し)",
}
# 定型文のとき、キャラのせりふの前に付けるひとこと(キャラの口調を消さないよう、短い前置きだけにする)
STRATEGY_DROP_PREFIX = {"aggressive": "攻めきった!", "normal": "", "cautious": "手の内はここまで。"}
STRATEGY_SOLD_PREFIX = {"aggressive": "狙いどおり!", "normal": "", "cautious": "静かに、いただきます。"}

# キャラ別の定型文(Gemini が使えないとき・弾いたとき)。番号で回して、同じキャラが並んでも少し変える
DROP_LINES = {
    "standard": ["ここまでにします。良い方に渡りますように。", "残念ですが、ここで降ります。", "予算を超えました。ありがとうございました。"],
    "osaka": ["あかん、高すぎるわ〜!ええ人に渡りや〜", "もう一声…いや、ここまでや!おおきに!", "うちの財布が泣いとるわ、降りるで〜"],
    "butler": ["これ以上は控えさせていただきます。お見事です。", "旦那様のご予算はここまでにございます。", "誠に残念ながら、ここで失礼いたします。"],
    "direct": ["悔しいけど予算オーバー!大事にしてくれ!", "くっ、ここまでだ!", "次こそは絶対に…!"],
    "kyoto": ["ほな、うちはここで失礼しますえ。", "ええお品やけど、ここまでどす。おおきに。", "大事にしてもろておくれやす。"],
    "edokko": ["くぅ〜、ここで降りるぜ。大事にしな!", "引き際も粋のうちよ。あばよ!", "惜しいねえ、ここまでだ!"],
    "samurai": ["無念。ここで退くでござる。", "潔く身を引くでござる。お見事。", "勝負あり。拙者はここまででござる。"],
    "gyaru": ["え〜高すぎ〜!ここで降りるね〜", "マジ悔しい〜、でもここまで!", "次は負けないから〜!"],
    "analyst": ["想定を超えたため、ここで撤退します。", "費用対効果が合わないので降ります。", "ここで降ります。妥当な判断です。"],
    "neko": ["高すぎるにゃ…降りるにゃ。", "ここまでにゃ。大事にしてにゃ。", "お昼寝して次を待つにゃ。"],
}
SOLD_LINES = {
    "standard": "落札しました!ありがとうございます。",
    "osaka": "やったで〜!ええ買い物させてもろたわ!",
    "butler": "旦那様のお申し付けどおり、無事に落札いたしました。",
    "direct": "これずっと探してたんです!落札!",
    "kyoto": "おおきに。ええお買い物させてもらいました。",
    "edokko": "よっしゃ、落札だ!いい買い物したぜ!",
    "samurai": "かたじけない。見事、落札いたしたでござる。",
    "gyaru": "やった〜落札!めっちゃうれしい〜!",
    "analyst": "落札しました。妥当な価格と評価します。",
    "neko": "落札したにゃ。うれしいにゃ〜。",
}
FINAL_DUEL_LINE = "残り2人の一騎打ち!"
NO_SALE_LINE = "最低落札価格に届かず、今回は不成立です。"


def persona_or_standard(persona: str | None) -> str:
    return persona if persona in PERSONAS else "standard"


def strategy_or_normal(strategy: str | None) -> str:
    return strategy if strategy in STRATEGIES else DEFAULT_STRATEGY


def _yen(n: int | None) -> str:
    return f"{n:,}円" if n is not None else "未定"


# ---------- セールストーク ----------
def _fallback_pitch(title: str, start_price: int, ai_market_price: int | None) -> str:
    if ai_market_price and ai_market_price > start_price:
        return (f"さあ本日の目玉、「{title}」!AI の相場予測はなんと{_yen(ai_market_price)}、それが{_yen(start_price)}からのスタートです!"
                "上限を入れるだけ、あとは AI 代理人が競ってくれます!")
    return f"さあ本日の目玉、「{title}」!{_yen(start_price)}からのスタートです!上限を入れるだけ、あとは AI 代理人が競ってくれます!"


def generate_sales_pitch(title: str, description: str, start_price: int, ai_market_price: int | None) -> tuple[str, str]:
    """AI 専属店員の攻めの実演販売トーク(2〜3文)。返り値は (トーク, "gemini" | "fallback")。"""
    allowed = {start_price} | ({ai_market_price} if ai_market_price else set())
    allowed |= numbers_in(f"{title}\n{description}")  # 商品名・説明の数字(年代・型番)は書いてよい
    data = _ask_json(
        "あなたはテレビ通販の実演販売のような、熱量の高い名物店員です。フリマアプリのライブ競りの開始前に、次の商品を2〜3文で紹介してください。\n"
        "条件:日本語で合計120字以内。商品説明にない事実(付属品・サイズ・新品など)を足さない。金額に触れるなら下の2つだけ。"
        "最後は「上限を入れて参加しよう」という呼びかけ。\n"
        f"商品名: {title}\n商品説明: {description[:300] or 'なし'}\n開始価格: {_yen(start_price)}\n"
        f"AI の相場予測: {_yen(ai_market_price)}\n"
        '出力は JSON: {"pitch": "..."}', give_up=PITCH_GIVE_UP_SECONDS)
    pitch = (data or {}).get("pitch")
    if isinstance(pitch, str) and 10 <= len(pitch.strip()) <= PITCH_CHARS_LIMIT and _amounts_ok(pitch, allowed) \
            and not check_rules(pitch) and not unsupported_claims(pitch, f"{title}\n{description}"):
        return format_yen(pitch.strip()), "gemini"  # 検査の後で書き方だけそろえる
    return format_yen(_fallback_pitch(title, start_price, ai_market_price)), "fallback"


def unsupported_claims(text: str, source: str) -> list[str]:
    """セールストークの中の誇張・断定の言葉のうち、商品名・説明に無いもの(空なら問題なし)。"""
    plain = lambda t: unicodedata.normalize("NFKC", t).lower()  # noqa: E731
    got, src = plain(text), plain(source)
    return [w for w in PITCH_CLAIM_WORDS if plain(w) in got and plain(w) not in src]


# ---------- 実況・脱落のひとこと ----------
_NUMBER = re.compile(r"\d[\d,]*")


def _amounts_ok(text: str, allowed: set[int]) -> bool:
    """文に出てくる数字(3 桁以上 = 金額らしいもの)が、すべて出してよい金額か。全角数字・「1,000」の形も見る。
    2 桁以下(「2人」「残り2人」など)は金額ではないので見ない。「1万円」「5千円」の書き方も見る(BE レビュー指摘 9)。"""
    for m in _NUMBER.finditer(unicodedata.normalize("NFKC", text)):
        digits = m.group().replace(",", "")
        if len(digits) >= 3 and int(digits) not in allowed:
            return False
    return numbers_in(text) <= allowed


def _clean(text) -> str | None:
    return text.strip() if isinstance(text, str) and text.strip() else None


def how_price_was_set(final_price: int | None, second_highest_cap: int | None, total_bidders: int | None) -> str:
    """落札額の決まり方を、事実どおりに 1 文で言う(実況の 2 行目)。
    2 番目に高い上限で決まったのは、2 番目の上限が最低落札価格以上だったときだけ。入札が 1 人のときと、2 番目が最低落札価格に
    届かなかったときは、出品者が決めた最低落札価格で決まる(はじめはいつも「2番目に高い上限で」と言っていた。BE レビュー指摘 7)。"""
    if second_highest_cap is not None and final_price is not None and final_price <= second_highest_cap:
        return "落札額は2番目に高い上限で決まりました。正直に上限を入れるのがいちばん得です。"
    if not second_highest_cap:
        return "参加が1人だったので、出品者が決めた最低落札価格で落札です。"
    return "2番目の上限が最低落札価格に届かなかったので、出品者が決めた最低落札価格で落札です。"


def _fallback_lines(events: list[dict], outcome: str, final_price: int | None, title: str,
                    winner_nickname: str | None, second_highest_cap: int | None = None,
                    total_bidders: int | None = None,
                    strategies: dict[str, str] | None = None) -> tuple[list[dict], list[str]]:
    strategies = strategies or {}
    strategy_of = lambda e: strategy_or_normal(strategies.get(e.get("bid_id")))  # noqa: E731
    seen: dict[str, int] = {}
    out = []
    for e in events:
        line = e.get("line")
        if e["kind"] == "drop":
            p = persona_or_standard(e.get("persona"))
            line = STRATEGY_DROP_PREFIX[strategy_of(e)] + DROP_LINES[p][seen.get(p, 0) % len(DROP_LINES[p])]
            seen[p] = seen.get(p, 0) + 1
        elif e["kind"] == "final_duel":
            line = FINAL_DUEL_LINE
        elif e["kind"] == "sold":
            line = STRATEGY_SOLD_PREFIX[strategy_of(e)] + SOLD_LINES[persona_or_standard(e.get("persona"))]
        elif e["kind"] == "no_sale":
            line = NO_SALE_LINE
        out.append({**e, "line": line})
    if outcome == "sold":
        commentary = [f"「{title[:20]}」、{winner_nickname}さんが{_yen(final_price)}で落札!",
                      how_price_was_set(final_price, second_highest_cap, total_bidders)]
    else:
        # 「入れた上限はだれにも公開されません」とは言わない:不成立のときは全員の上限が「降りた価格」として画面に出る
        commentary = ["今回は最低落札価格に届かず、成立しませんでした。", "また挑戦してください!"]
    return out, commentary


def fallback_auction_lines(title: str, events: list[dict], outcome: str, final_price: int | None,
                           winner_nickname: str | None, second_highest_cap: int | None = None,
                           total_bidders: int | None = None,
                           strategies: dict[str, str] | None = None) -> tuple[list[dict], list[str], str]:
    """Gemini を呼ばずに定型文だけで埋める(closing のまま止まった部屋を引き取るとき。すぐ締めたいので待たない)。"""
    out, commentary = _fallback_lines(events, outcome, final_price, title, winner_nickname, second_highest_cap, total_bidders,
                                      strategies)
    return out, commentary, "fallback"


def _speaker(e: dict, notes: dict, strategies: dict | None = None) -> str:
    """場面 1 つを JSON の 1 行にする(ひとことに引用符が入っていても壊れないよう json.dumps で作る)。"""
    return json.dumps({"i": e["_i"], "kind": e["kind"], "nickname": e.get("nickname"),
                       "character": PERSONA_LABELS[persona_or_standard(e.get("persona"))],
                       "strategy": STRATEGY_LABELS[strategy_or_normal((strategies or {}).get(e.get("bid_id")))],
                       "price": e["price"], "note": (notes.get(e.get("bid_id")) or "")[:60]}, ensure_ascii=False)


def generate_auction_lines(title: str, events: list[dict], outcome: str, final_price: int | None,
                           winner_nickname: str | None, winner_persona: str | None,
                           notes: dict[str, str] | None = None, second_highest_cap: int | None = None,
                           total_bidders: int | None = None,
                           strategies: dict[str, str] | None = None) -> tuple[list[dict], list[str], str]:
    """各イベントにせりふ(line)を入れ、実況 2 行を作る。返り値は (events, commentary, "gemini" | "fallback")。

    notes = {bid_id: 参加者のひとこと}(キャラに合わせたせりふの材料。金額の計算には関係ない)。
    strategies = {bid_id: 戦略}(攻め・ふつう・控えめ。せりふの演出だけ。金額の計算には関係ない)。
    Gemini の返事は全部確かめ、1 つでもだめなら全部を定型文にする(半分だけ Gemini、は口調が混ざって不自然なため)。
    """
    notes, strategies = notes or {}, strategies or {}
    fallback_events, fallback_commentary = _fallback_lines(events, outcome, final_price, title, winner_nickname,
                                                           second_highest_cap, total_bidders, strategies)
    speaking = [{**e, "_i": i} for i, e in enumerate(events) if e["kind"] in ("drop", "sold")]
    if not speaking:
        return _formatted(fallback_events, fallback_commentary, "fallback")
    allowed = {e["price"] for e in events} | ({final_price} if final_price else set()) | {events[0]["price"]}
    allowed |= numbers_in(title)  # 商品名の数字(型番・弾の番号)は言ってよい。「Nikon D5300」で全部が定型文になっていた(最終 BE レビュー 5-5)
    data = _ask_json(
        "あなたはフリマアプリの「AI ライブ競り」の実況アナウンサー兼、各参加者の AI 代理人の声優です。\n"
        "価格がせり上がり、上限を超えた人から降りていきました。各参加者のキャラクターの口調で、その場面のひとこと(各40字以内)を書いてください。\n"
        "kind=drop は降りるときの潔い・悔しいひとこと。kind=sold は落札した人の喜びのひとこと。note は参加者が入れたひとことで、内容に軽く触れてよい。\n"
        "strategy は参加者が選んだ戦略で、口調(character)はそのままに振る舞いだけを変える。"
        "攻め=序盤で降りる人も強気で威勢がいい(「まだ本気を出してない!」のような負けん気)。"
        "控えめ=手の内を明かさない、含みのある静かな言い回し(「今日は様子見にしておきます」など)。ふつう=自然体。\n"
        "実況では、だれかの戦略(攻め・ふつう・控えめ)にも、その言い換え(強気・慎重・手の内・様子見など)にも触れない。"
        "戦略は本人にしか見えない手の内なので、実況は値段の動きと会場の盛り上がりだけを伝える。\n"
        "実況(commentary)は2行(各60字以内)で、会場を盛り上げる。\n"
        "禁止:下に無い金額を書く・だれかの上限を推測して書く・人を傷つける言葉。金額を書くなら price の値か落札額だけ。\n"
        "実況とひとことでは、落札額の決まり方・だれかの上限・最低落札価格には触れない(「上限」「最低落札」という言葉を使わない。"
        "決まり方は画面に別に出す)。サクラ・仕込み・やらせの話をしない。\n"
        "落札した人のひとことと実況では、落札した人がもっと出せた・その金額まで出すつもりだった、と読める言い方をしない"
        "(「まだ出せた」「余裕」「◯◯まで出すつもり」など)。\n"
        f"商品名: {title}\n結果: {'落札' if outcome == 'sold' else '不成立'}\n落札額: {_yen(final_price)}\n"
        f"落札者: {winner_nickname or 'なし'}({PERSONA_LABELS[persona_or_standard(winner_persona)] if winner_persona else 'なし'})\n"
        "場面:\n" + "\n".join(_speaker(e, notes, strategies) for e in speaking) + "\n"
        '出力は JSON: {"lines": [{"i": 0, "line": "..."}], "commentary": ["...", "..."]}', give_up=GIVE_UP_SECONDS)
    got = _valid(data, speaking, allowed)
    if got is None:
        return _formatted(fallback_events, fallback_commentary, "fallback")
    lines, commentary = got
    merged = [{**e, "line": lines.get(i, fe["line"])} for i, (e, fe) in enumerate(zip(events, fallback_events))]
    return _formatted(merged, commentary, "gemini")


def _formatted(events: list[dict], commentary: list[str], source: str) -> tuple[list[dict], list[str], str]:
    """せりふと実況の金額の書き方を ¥5,800 の形にそろえる(検査の後。画面と保存の前)。"""
    return ([{**e, "line": format_yen(e["line"])} if isinstance(e.get("line"), str) else e for e in events],
            [format_yen(c) for c in commentary], source)


def _has_ng(text: str) -> bool:
    plain = unicodedata.normalize("NFKC", text)
    return any(w in plain for w in LINE_NG_WORDS)


def _names_strategy(text: str) -> bool:
    plain = unicodedata.normalize("NFKC", text)
    return any(w in plain for w in STRATEGY_WORDS)


def _hints_winner_limit(text: str, up_to: bool) -> bool:
    plain = unicodedata.normalize("NFKC", text)
    return any(w in plain for w in WINNER_LIMIT_WORDS) or (up_to and _AMOUNT_UP_TO.search(plain) is not None)


def _valid(data: dict | None, speaking: list[dict], allowed: set[int]) -> tuple[dict[int, str], list[str]] | None:
    if not data or not isinstance(data.get("lines"), list) or not isinstance(data.get("commentary"), list):
        return None
    want = {e["_i"] for e in speaking}
    sold = {e["_i"] for e in speaking if e["kind"] == "sold"}
    lines: dict[int, str] = {}
    for row in data["lines"]:
        if not isinstance(row, dict) or row.get("i") not in want:
            return None
        text = _clean(row.get("line"))
        if not text or len(text) > LINE_CHARS_LIMIT or not _amounts_ok(text, allowed) or check_rules(text) \
                or _has_ng(text) or (row["i"] in sold and _hints_winner_limit(text, up_to=True)):
            return None
        lines[row["i"]] = text
    commentary = [_clean(c) for c in data["commentary"]]
    if set(lines) != want or len(commentary) != 2 or any(not c or len(c) > COMMENTARY_CHARS_LIMIT
                                                          or not _amounts_ok(c, allowed) or check_rules(c) or _has_ng(c)
                                                          or _hints_winner_limit(c, up_to=False) or _names_strategy(c)
                                                          for c in commentary):
        return None
    return lines, commentary

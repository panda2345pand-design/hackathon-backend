"""AI ライブ競りのユースケース:部屋を作る・上限を入れる・締める・自分の結果を見る。

役割の分担(1対1 の AI 交渉と同じ考え方):
- 誰が勝つか・いくらか → 規則(auction_rule。ヴィックリー型)。キャラ(persona)は渡さない
- 脱落のひとこと・実況・セールストーク → Gemini(auction_ai)。使えなければキャラ別の定型文
- 締め処理 → 締切を過ぎた最初の GET(または作成者の「今すぐ締める」)が行う(遅延評価)。
  タイマーやバックグラウンドの処理を持たない理由:Cloud Run はリクエストが無いあいだ CPU が止まるので、時刻で動く処理を当てにできない。
  同時に何人が GET しても締めるのは 1 回だけ:UPDATE ... WHERE status='open' の条件付き更新で、変えられた 1 リクエストだけが進む。
  締めている途中でそのリクエストが落ちても、closing のまま 20 秒たったら次の GET が定型文で締め直す。

秘密:上限(cap)は本人の /me だけ、最低落札価格(reserve_price)はどこにも返さない。ゲストの合言葉は SHA-256 だけを保存する。
"""
import hashlib
import json
import re
import secrets
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.errors import Conflict, Forbidden, NotFound, TooManyRequests, Unauthorized, Unprocessable
from app.models.auction import (AUCTION_CLOSED, AUCTION_CLOSING, AUCTION_OPEN, MODE_MEMBER, Auction, AuctionBid,
                                new_auction, new_auction_bid)
from app.models.entities import ACCEPTED, SOLD, User, new_offer
from app.repositories import auctions as repo
from app.repositories import offers as offers_repo
from app.services import auction_ai, auction_rule
from app.services import items as items_service
from app.services.ai import check_rules

MAX_PARTICIPANTS = 60
# 入札の回数制限(1 分あたり)。人ごと(会員 = ログインの人、ゲスト = 合言葉)は 15 回、IP ごとは 300 回。
# はじめは IP ごとに 15 回だけだった。会場の Wi-Fi では全員が同じ IP に見えるので、16 人目から 429 になっていた(FE レビュー指摘 3)。
# 合言葉を持たない初めての入札は人を見分けられないので、IP ごとの 300 回と満員(MAX_PARTICIPANTS)だけで止める
RATE_LIMIT, IP_RATE_LIMIT, RATE_WINDOW_SECONDS = 15, 300, 60.0
# 合言葉を持たない初めての入札(= 新しい席)は、IP ごとに 1 分 60 回まで。会場の全員が同じ IP でも満員(60 人)まで入れる数で、
# 1 台が数秒で残りの席を全部取ることは止める(BE レビュー指摘 11)
NEW_SEAT_IP_RATE_LIMIT = 60
STUCK_SECONDS = 20  # closing のままこれだけたったら、締め処理が落ちたとみなして定型文で締め直す
LIST_LIMIT = 10
MIN_GUEST_TOKEN_CHARS = 20  # これより短い合言葉は当て推量で他人の入札を上書きできるので受け取らず、新しく発行する
OFFER_MESSAGE = "AI ライブ競りで落札しました"
# 会場の大画面に出るので、ニックネームとひとことは悪口と個人情報を弾く(代表例だけ)。
# 出品禁止物の規則(check_rules)は使わない:「子猫のために!」「現金で払うで」まで 422 になっていた(BE レビュー指摘 15)。
# 部屋の商品名・説明は出品と同じなので、出品禁止物の規則も使う(_check_words)
# ひらがなの「しね」「ころす」とカタカナの「バカ」は、言葉の途中にもよく出る(「安いしね」「わたしね」「よしね」「にしねこ」
# 「こころすこし」「ところすごい」「バカンス」「ワカバカフェ」)。そのまま探すとふつうの文が 422 になっていたので(最終 BE レビュー 5-4)、
# 前後がひらがな(バカはカタカナ)のときは、別の言葉の一部とみなして通す。よく使う悪口の形(「まじしね」「しねよ」「ぶっころす」)は別に弾く
_HIRA, _KATA = "ぁ-ゖー", "ァ-ヺー"
NG_WORDS = (  # (画面に出す語, 探す形)。「ばかり」に当たる「ばか」は入れない
    ("死ね", re.compile("死ね")), ("殺す", re.compile("殺す")),
    ("しね", re.compile(rf"(?<![{_HIRA}])しね(?![{_HIRA}])|しねよ|まじしね")),
    ("ころす", re.compile(rf"(?<![{_HIRA}])ころす|ぶっころ")),
    ("キモい", re.compile("キモい")), ("きもい", re.compile("きもい")), ("うざい", re.compile("うざい")),
    ("バカ", re.compile(rf"(?<![{_KATA}])バカ(?!ンス)")),
    ("fuck", re.compile("fuck", re.IGNORECASE)), ("shit", re.compile("shit", re.IGNORECASE)),
)
PERSONAL_PATTERNS = (re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+"),           # メールアドレス
                     re.compile(r"0\d{1,4}-?\d{1,4}-?\d{3,4}"),           # 電話番号
                     re.compile(r"住所|電話番号|LINE\s*ID", re.IGNORECASE))

# 仕込みの AI 代理人(デモで人が集まらなくても競りが成立して盛り上がるように)。上限は最低落札価格の前後にばらす
DEMO_BOTS = (
    ("アキラ(執事)", "butler", "旦那様のお使いで参りました。", (0.85, 1.00)),
    ("みさき(大阪)", "osaka", "ええもんは早いもん勝ちやで!", (1.00, 1.18)),
    ("たかし(マニア)", "direct", "これずっと探してたんです!", (1.10, 1.35)),
)

# 仕込みの AI 代理人の戦略(せりふの演出だけ)。キャラ → 戦略。デモで 3 種の言い回しが見えるようにばらす
DEMO_BOT_STRATEGIES = {"butler": "cautious", "osaka": "aggressive", "direct": "normal"}

_rng = secrets.SystemRandom()
_rate_lock = threading.Lock()
_rate: dict[str, deque] = {}


def _now() -> datetime:
    """秒より細かい部分を捨てた UTC。MySQL の DATETIME は秒までしか持たないので、
    「書いた時刻と同じなら」の条件付き更新(締め処理の引き取り)が MySQL でも一致するようにそろえる。"""
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def iso(dt: datetime | None) -> str | None:
    """DB の時刻(UTC・タイムゾーンなし)を、画面が読める「…Z」の形にする。"""
    return dt.replace(tzinfo=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z") if dt else None


def server_now() -> str:
    return iso(datetime.now(timezone.utc).replace(tzinfo=None))


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def reset_rate_limits() -> None:
    """テスト用:人ごと・IP ごとの回数を空にする。"""
    with _rate_lock:
        _rate.clear()


def _check_rate(key: str, limit: int) -> None:
    """key = "ip:…" / "user:…" / "token:…"。直近 RATE_WINDOW_SECONDS 秒の回数が limit に届いていたら 429。"""
    t = time.monotonic()
    with _rate_lock:
        q = _rate.setdefault(key, deque())
        while q and t - q[0] > RATE_WINDOW_SECONDS:
            q.popleft()
        if len(q) >= limit:
            raise TooManyRequests("入札が多すぎます。少し待ってからもう一度どうぞ", "rate_limited")
        q.append(t)
        if len(_rate) > 10_000:  # 古い IP を捨てて、メモリを使い続けない
            for k in [k for k, v in _rate.items() if not v or t - v[-1] > RATE_WINDOW_SECONDS]:
                _rate.pop(k, None)


def _bad_word(text: str) -> str | None:
    return next((w for w, pattern in NG_WORDS if pattern.search(text)), None)


def _check_words(*texts: str) -> None:
    """部屋の商品名・説明:出品禁止物の規則と悪口。"""
    joined = "\n".join(texts)
    reason = check_rules(joined)
    if not reason:
        hit = _bad_word(joined)
        reason = f"使えない言葉が含まれています(「{hit}」)" if hit else None
    if reason:
        raise Unprocessable(reason, "prohibited")


def _check_bid_words(*texts: str) -> None:
    """ニックネームとひとこと:悪口と個人情報だけ(大画面に出るため)。"""
    joined = "\n".join(texts)
    hit = _bad_word(joined)
    if hit:
        raise Unprocessable(f"使えない言葉が含まれています(「{hit}」)", "prohibited")
    if any(p.search(joined) for p in PERSONAL_PATTERNS):
        raise Unprocessable("連絡先などの個人情報は書けません", "prohibited")


def get(db: Session, join_code: str) -> Auction:
    a = repo.by_code(db, join_code)
    if not a:
        raise NotFound("ライブ競りが見つかりません", "auction_not_found")
    return a


def _new_code(db: Session) -> str:
    for _ in range(20):
        code = f"{secrets.randbelow(1_000_000):06d}"
        if not repo.code_exists(db, code):
            return code
    raise Conflict("参加コードを作れませんでした。もう一度お試しください", "join_code_exhausted")


# ---------- 作る ----------
def create(db: Session, user: User, item_id: str | None, title: str, description: str, image_url: str | None,
           start_price: int, reserve_price: int, duration_seconds: int, mode: str, seed_demo_bots: bool) -> Auction:
    if reserve_price < start_price:
        raise Unprocessable("最低落札価格は開始価格以上にしてください", "invalid_reserve")
    if mode == MODE_MEMBER and not settings.auction_member_mode:
        raise Unprocessable("本番購入モードの競りは準備中です", "member_mode_unavailable")
    if seed_demo_bots and mode == MODE_MEMBER:
        # 本当にお金が動く部屋に仕込みの代理人が入ると、本物の買い手の落札額を押し上げる(さくら入札と同じ)。体験モードだけにする
        raise Unprocessable("仕込みの AI 代理人は、体験モード(お金が動かない部屋)でだけ使えます", "demo_bots_guest_only")
    title, description = title.strip(), description.strip()
    _check_words(title, description)
    ai_market_price = None
    if item_id:
        item = items_service.get(db, item_id)
        if item.seller_id != user.id:  # ほかの人の商品で競りを開き、承諾済みの交渉を作れてしまわないように
            raise Forbidden("自分が出品した商品だけ競りにかけられます", "not_seller")
        if item.status == SOLD:
            raise Conflict("この商品は売り切れです", "sold")
        ai_market_price = item.predicted_price
        image_url = image_url or item.image_url
    db.rollback()  # Gemini を待つ数秒のあいだ、読み取りのトランザクションを開けたままにしない
    pitch, pitch_source = auction_ai.generate_sales_pitch(title, description, start_price, ai_market_price)
    auction = repo.add(db, new_auction(user.id, _new_code(db), item_id, title, description, image_url, start_price,
                                       reserve_price, ai_market_price, pitch, pitch_source, mode,
                                       _now() + timedelta(seconds=duration_seconds)))
    if seed_demo_bots:
        _seed_bots(db, auction)
    db.commit()
    return auction


def _seed_bots(db: Session, auction: Auction) -> None:
    """仕込みの 3 人(体験モードの部屋だけ。create で member を断っている。is_demo_bot=True の入札を作るのはここだけ)。上限は 100 円単位(人と同じ規則で戦う)。入った時刻は 1 秒ずつずらす(同額のときの順番を決めておく)。"""
    for i, (nickname, persona, note, (lo, hi)) in enumerate(DEMO_BOTS):
        cap = auction_rule.ceil100(int(auction.reserve_price * _rng.uniform(lo, hi)))
        repo.add(db, new_auction_bid(auction.id, nickname, persona, note, max(100, cap), is_demo_bot=True,
                                     created_at=auction.created_at.replace(microsecond=0) + timedelta(seconds=i),
                                     strategy=DEMO_BOT_STRATEGIES.get(persona, auction_ai.DEFAULT_STRATEGY)))


# ---------- 上限を入れる ----------
def _hold_open(db: Session, auction_id: str) -> None:
    """入札を書く直前に、部屋がまだ受付中かを「書き込み」で確かめる(BE レビュー指摘 5)。
    読んで確かめるだけだと、その直後に締めが入札の一覧を読み終え、あとから書いた入札が 200 なのに結果に入らなかった。
    部屋の行に UPDATE をかけると、締めの「open → closing」の UPDATE と順番が付く(MySQL は行ロック、SQLite は書き込みのロック):
    - 先にこちらが通れば、締めはこちらの commit を待ってから入札を読むので、この入札は結果に入る
    - 先に締めが通っていれば、ここで 0 行になるので 409 で断る(書きかけの入札は捨てる)"""
    if not repo.hold_open(db, auction_id, _now()):
        db.rollback()
        raise Conflict("この競りは締め切りました", "auction_closed")



def place_bid(db: Session, join_code: str, user: User | None, ip: str, nickname: str, cap: int, persona: str,
              note: str, guest_token: str | None, strategy: str = auction_ai.DEFAULT_STRATEGY) -> tuple[AuctionBid, str, bool]:
    """返り値は (入札, 本人に返す合言葉, 上書きしたか)。同じ合言葉(member は同じ会員)なら締切まで何度でも上書きできる。"""
    _check_rate(f"ip:{ip}", IP_RATE_LIMIT)
    token = guest_token if guest_token and len(guest_token) >= MIN_GUEST_TOKEN_CHARS else None
    if user:
        _check_rate(f"user:{user.id}", RATE_LIMIT)
    elif token:
        _check_rate(f"token:{hash_token(token)}", RATE_LIMIT)
    else:
        _check_rate(f"new-seat:{ip}", NEW_SEAT_IP_RATE_LIMIT)
    a = get(db, join_code)
    if a.status != AUCTION_OPEN or _now() >= a.entry_closes_at:
        raise Conflict("この競りは締め切りました", "auction_closed")
    if a.mode == MODE_MEMBER:
        if not user:
            raise Unauthorized("この競りはログインした会員だけが参加できます")
        if user.id == a.created_by:
            raise Forbidden("自分が開いた競りには入札できません", "own_auction")
    nickname, note = nickname.strip(), note.strip()
    if not nickname:
        raise Unprocessable("ニックネームを入れてください", "invalid_nickname")
    _check_bid_words(nickname, note)
    persona = auction_ai.persona_or_standard(persona)
    strategy = auction_ai.strategy_or_normal(strategy)

    existing = repo.bid_by_user(db, a.id, user.id) if a.mode == MODE_MEMBER else (
        repo.bid_by_token(db, a.id, hash_token(token)) if token else None)
    if existing:
        if not token or existing.guest_token_hash != hash_token(token):
            token = secrets.token_urlsafe(24)  # 会員がほかの端末から入れ直したとき:新しい合言葉に替える
            existing.guest_token_hash = hash_token(token)
        existing.nickname, existing.cap, existing.persona, existing.note = nickname, cap, persona, note
        existing.strategy = strategy
        existing.updated_at = _now()  # created_at(同額のときの順番)は変えない
        _hold_open(db, a.id)
        db.commit()
        return existing, token, True

    if repo.count_bids(db, a.id) >= MAX_PARTICIPANTS:
        raise Conflict(f"この競りは満員です(最大 {MAX_PARTICIPANTS} 人)", "room_full")
    if a.mode == MODE_MEMBER or not token:
        token = secrets.token_urlsafe(24)
    try:
        _hold_open(db, a.id)
        bid = repo.add(db, new_auction_bid(a.id, nickname, persona, note, cap,
                                           user_id=user.id if a.mode == MODE_MEMBER else None,
                                           guest_token_hash=hash_token(token), strategy=strategy))
        db.commit()
    except IntegrityError:  # 同じ合言葉で同時に 2 回送られた
        db.rollback()
        raise Conflict("同じ参加者からの入札が重なりました。もう一度お試しください", "duplicate_bid")
    return bid, token, False


# ---------- 締める(遅延評価) ----------
def refresh(db: Session, join_code: str) -> Auction:
    """部屋を読み、締切を過ぎていれば締める。GET /auctions/{code} と /me と /close-now の入口。"""
    a = get(db, join_code)
    now = _now()
    if a.status == AUCTION_OPEN and now >= a.entry_closes_at:
        if repo.claim_closing(db, a.id, now):
            db.commit()
            _close(db, a.id, now, use_gemini=True)
        else:
            db.rollback()  # ほかのリクエストが先に締めはじめた
    elif a.status == AUCTION_CLOSING and a.closing_started_at and now - a.closing_started_at >= timedelta(seconds=STUCK_SECONDS):
        if repo.reclaim_stuck(db, a.id, a.closing_started_at, now):
            db.commit()
            _close(db, a.id, now, use_gemini=False)
        else:
            db.rollback()
    db.expire_all()
    return get(db, join_code)


def _close(db: Session, auction_id: str, started_at: datetime, use_gemini: bool) -> None:
    a = db.get(Auction, auction_id)
    bids = repo.bids(db, auction_id)
    result = auction_rule.run([auction_rule.Bid(b.id, b.nickname, b.persona, b.cap, b.created_at, b.strategy) for b in bids],
                              a.start_price, a.reserve_price)
    notes = {b.id: b.note for b in bids}
    strategies = {b.id: b.strategy for b in bids}  # せりふの演出だけに使う(結果の JSON には入れない)
    title, mode, item_id = a.title, a.mode, a.item_id
    winner = next((b for b in bids if b.id == result["winner_bid_id"]), None)
    winner_user_id = winner.user_id if winner else None
    db.rollback()  # Gemini を待つあいだ、トランザクションを開けたままにしない
    args = (title, result["events"], result["outcome"], result["final_price"], result["winner_nickname"])
    how = {"second_highest_cap": result["second_highest_cap"], "total_bidders": result["total_bidders"]}
    if use_gemini:
        events, commentary, source = auction_ai.generate_auction_lines(*args, result["winner_persona"], notes=notes,
                                                                        strategies=strategies, **how)
    else:
        events, commentary, source = auction_ai.fallback_auction_lines(*args, strategies=strategies, **how)
    public = {**result, "events": events, "commentary": commentary, "source": source}

    offer_id = None
    if mode == MODE_MEMBER and winner_user_id and item_id and result["outcome"] == auction_rule.SOLD:
        # 既存の購入の流れ(POST /items/{id}/purchase)が、そのまま落札額で通るように承諾済みの交渉を作る
        item = items_service.get(db, item_id)
        if item.status != SOLD and item.seller_id != winner_user_id:
            offer_id = offers_repo.add(db, new_offer(item.id, winner_user_id, result["final_price"], OFFER_MESSAGE,
                                                     auction_rule.RULE_SUMMARY, status=ACCEPTED)).id
    done = repo.finish(db, auction_id, started_at, {
        "closed_at": _now(), "result_json": json.dumps(public, ensure_ascii=False),
        "winner_bid_id": result["winner_bid_id"], "final_price": result["final_price"], "offer_id": offer_id})
    if done:
        db.commit()  # 結果と承諾済みの交渉を一緒に保存する(片方だけ残らない)
    else:
        db.rollback()  # 待っているあいだに、ほかのリクエストが締め直した


def close_now(db: Session, join_code: str, user: User) -> Auction:
    a = get(db, join_code)
    if a.created_by != user.id:
        raise Forbidden("競りを開いた人だけが締め切れます", "not_creator")
    if a.status == AUCTION_OPEN:
        a.entry_closes_at = min(a.entry_closes_at, _now())
        db.commit()
    return refresh(db, join_code)


# ---------- 読む ----------
def recent(db: Session) -> tuple[list[Auction], dict[str, int]]:
    rows = repo.recent(db, LIST_LIMIT, _now())
    return rows, repo.participant_counts(db, [a.id for a in rows])


def bids(db: Session, auction: Auction) -> list[AuctionBid]:
    return repo.bids(db, auction.id)


def result_of(auction: Auction) -> dict | None:
    return json.loads(auction.result_json) if auction.status == AUCTION_CLOSED and auction.result_json else None


def me(db: Session, join_code: str, token: str | None, user: User | None) -> dict:
    a = refresh(db, join_code)
    b = repo.bid_by_token(db, a.id, hash_token(token)) if token else None
    if not b and user:
        b = repo.bid_by_user(db, a.id, user.id)
    if not b:
        return {"joined": False, "status": a.status, "item_id": a.item_id}
    result = result_of(a)
    won = bool(result and result["winner_bid_id"] == b.id)
    dropped = next((e["price"] for e in (result or {}).get("events", []) if e["kind"] == "drop" and e["bid_id"] == b.id), None)
    can_purchase = False
    if won and a.offer_id and a.item_id and user and b.user_id == user.id:
        can_purchase = items_service.get(db, a.item_id).status != SOLD
    # 「もし上限を別の額にしていたら」。本人がもう知っている値(自分の上限・勝ち負け・落札額・結果に出ている 2 番目の上限)だけから作る。
    # ほかの人の上限と最低落札価格は渡さない(渡さなければ、どの行からも推測できない)
    what_if = auction_rule.what_if(b.cap, won, result["final_price"], result["second_highest_cap"]) if result else None
    return {"joined": True, "bid_id": b.id, "nickname": b.nickname, "persona": b.persona, "strategy": b.strategy,
            "my_cap": b.cap, "status": a.status, "won": won, "final_price": result["final_price"] if result else None,
            "saved_yen": b.cap - result["final_price"] if won else None, "dropped_at_price": dropped,
            "can_purchase": can_purchase, "item_id": a.item_id, "what_if": what_if}

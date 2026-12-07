"""お知らせ(アプリ内)のユースケース:作る・読む・既読にする。

作る関数(notify)は commit しない。呼び出し側の出来事(交渉を出した・購入した…)と同じトランザクションで保存する。
なぜ:出来事だけ保存されてお知らせが無い、またはその逆、という食い違いを作らないため。

WebSocket でつながっている画面への合図も、ここで予約する。送るのは呼び出し側が commit できた後(app/services/realtime.py)。
"""
from sqlalchemy.orm import Session

from app.models.entities import (AUTO_NEGOTIATION_AGREED, ITEM_SOLD, OFFER_ACCEPTED, OFFER_RECEIVED, OFFER_REJECTED,
                                 Item, Notification, User, new_notification)
from app.repositories import notifications as notifications_repo
from app.services import realtime

TITLE_MAX_CHARS = 30  # お知らせに入れる商品名の長さ。長い商品名(最大 100 字)で文が読みにくくならないように切る

# 種類ごとの文。{title} = 商品名、{amount} = 金額(¥5,800 の形)
MESSAGES = {
    OFFER_RECEIVED: "「{title}」に {amount} の価格交渉が届きました",
    OFFER_ACCEPTED: "「{title}」の価格交渉({amount})が承諾されました。この金額で購入できます",
    OFFER_REJECTED: "「{title}」の価格交渉({amount})は見送られました",
    ITEM_SOLD: "「{title}」が {amount} で売れました",
    AUTO_NEGOTIATION_AGREED: "「{title}」は、AI があなたの代わりに交渉して {amount} で合意しました",
}


# 「AI が代わりに合意した」お知らせに足す、出品者本人の得(取引しなかった場合と比べた得 = 合意額 − 最低価格)。
# {floor} = 交渉した時点の最低価格。このお知らせは出品者にしか届かないので、最低価格を書いても買い手には見えない。
# 「高く売れました」と書かない理由:合意の時点では、買い手はまだ購入を確定していない
SELLER_GAIN = "(あなたが入れた最低価格 {floor} より {gain} 高い金額です)"
SELLER_NO_GAIN = "(あなたが入れた最低価格 {floor} ちょうどの金額です)"


def short_title(title: str) -> str:
    return title if len(title) <= TITLE_MAX_CHARS else title[:TITLE_MAX_CHARS] + "…"


def message_for(type: str, title: str, amount: int, seller_floor: int | None = None) -> str:
    """seller_floor = 出品者の最低価格(出品者に届く「AI が代わりに合意した」お知らせのときだけ渡す)。渡すと、最低価格と比べた得を文の最後に足す。"""
    message = MESSAGES[type].format(title=short_title(title), amount=f"¥{amount:,}")
    if seller_floor is None:
        return message
    gain = SELLER_GAIN if amount > seller_floor else SELLER_NO_GAIN
    return message + gain.format(floor=f"¥{seller_floor:,}", gain=f"¥{amount - seller_floor:,}")


def notify(db: Session, user_id: str, type: str, item: Item, amount: int, seller_floor: int | None = None) -> Notification:
    """お知らせを 1 件作る(commit は呼び出し側)。commit できたら、宛先の画面に WebSocket で合図を送る。"""
    notification = notifications_repo.add(db, new_notification(user_id, type, message_for(type, item.title, amount, seller_floor), item.id))
    realtime.publish_after_commit(db, user_id, realtime_message(type, item.id))
    return notification


def realtime_message(type: str, item_id: str | None) -> dict:
    """WebSocket で送る合図。文や金額は入れない(画面が GET /me/notifications で読む)。"""
    return {"type": "notification", "notification_type": type, "item_id": item_id}


def list_for(db: Session, user: User, limit: int) -> tuple[list[Notification], int]:
    """(新しい順のお知らせ, 未読の件数)。未読の件数は limit に関係なく全体の数。"""
    return notifications_repo.by_user(db, user.id, limit), notifications_repo.unread_count(db, user.id)


def read_all(db: Session, user: User) -> int:
    """自分のお知らせをすべて既読にする。返り値は残りの未読の件数(= 0)。"""
    notifications_repo.mark_all_read(db, user.id)
    db.commit()
    return notifications_repo.unread_count(db, user.id)

"""規則の試し台(ログインなしで、AI 同士の価格交渉の規則を試す)。

なぜ作ったか:本物の交渉はログイン・商品・回数の上限(1 商品 5 回)が要り、審査員や初めての人が何度も試せない。
ここでは、自分で入れた 3 つの数字(出品価格・最低価格・上限)で、本番と同じ negotiation_rule.negotiate() を呼ぶだけにする。
- DB に書かない・読まない(本物の商品の最低価格は一切使わない)。Gemini も呼ばない(せりふは定型文、source="fallback")
- ai_inputs は、本番の交渉で Gemini に渡す項目・渡さない項目の名前(ai.negotiation_inputs)。試し台は Gemini を呼ばないので、
  「本番ではこうしている」という説明として返す(画面もそう書く)
- 乱数の種はリクエストごとにサーバーで作る(secrets)。入力から種を作ると、同じ数字で毎回同じ歩み寄り方になり、
  「何度でも試せる」意味が薄れるうえ、本番の種の作り方(商品 id・買い手 id・回数)とも関係がないため
"""
import secrets

from app.errors import Unprocessable
from app.services import ai, negotiation_rule


def run(list_price: int, min_price: int, max_price: int, pace: str = negotiation_rule.BALANCED) -> dict:
    if min_price > list_price:
        raise Unprocessable("最低価格は出品価格以下にしてください", "invalid_min_price")
    result = negotiation_rule.negotiate(list_price, min_price, max_price, seed=secrets.token_hex(16), pace=pace)
    messages = ai.fixed_negotiation_messages(result["rounds"], result["agreed_price"])
    return {
        "outcome": result["outcome"],
        "agreed_price": result["agreed_price"],
        "list_price": list_price,
        "rounds": [{**r, **m} for r, m in zip(result["rounds"], messages)],
        "source": "fallback",
        "rule": negotiation_rule.rule_text(),
        "ai_inputs": ai.negotiation_inputs(),
        "pace": negotiation_rule.normalize_pace(pace),
    }

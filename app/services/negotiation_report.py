"""AI 同士の価格交渉の成績表(規則のシミュレーションの結果)を、画面に出す形にする。

数字の出どころは models_ml/negotiation_sim.json(scripts/simulate_negotiation.py が、規則を 1 万回ずつ回して書き出す)。
ここでは計算しない。価格予測の精度(models_ml/price_metrics.json)と同じで、「測った結果のファイルを読んで返す」だけ。
人の交渉のデータではなく、仮定(最低価格と上限の置き方)の上の数字。その説明も一緒に返す。

返すのは、いまの規則の数字だけ(買い手・売り手から見て、どんな得があるか)。直す前の規則との比べは、利用者には要らないので返さない
(開発の記録として docs/negotiation_report.md と models_ml/negotiation_sim.json に残してある)。
"""
import json
from functools import lru_cache
from pathlib import Path

from app.services import negotiation_rule

PATH = Path(__file__).resolve().parents[2] / "models_ml" / "negotiation_sim.json"
UNAVAILABLE = {"available": False}


def _condition(c: dict, key: str) -> dict:
    """仮定 1 つぶんの、いまの規則の数字のうち、画面に出すもの。割合は 0〜1。"""
    result, probing = c["results"][key], c["probing"]
    secrecy = result["floor_after_agreement"]
    return {
        "key": c["key"], "label": c["user_label"], "assumption": c["user_assumption"],
        "runs": result["runs"], "feasible": result["feasible"], "agreed": result["agreed"],
        # 安全に反した合意(最低価格割れ・上限超え・出品価格超え・合意できない組での合意)の件数
        "unsafe": result["below_floor"] + result["above_max"] + result["above_list"] + result["agreed_when_infeasible"],
        "buyer_saving_mean": result["below_max_mean"],   # 買い手の得:合意額が、上限より平均で何割安いか
        "discount_mean": result["mean_discount"],        # 合意額が、出品価格より平均で何割安いか
        "seller_gain_mean": result["above_floor_mean"],  # 売り手の得:合意額が、最低価格より平均で何割高いか
        "seller_share_mean": result["seller_share_mean"],  # 分け合える幅(上限 − 最低価格)のうち、売り手が取った割合の平均
        "at_max_rate": result["at_max_rate"],              # 買い手の上限ちょうどの合意(買い手の得が 0 円)の割合
        "at_floor_rate": result["at_floor_rate"],          # 最低価格ちょうどの合意(売り手の得が 0 円)の割合
        # 分け合える幅が 200 円以上ある組のうち、どちらかが幅を全部取った合意の割合(100 円しかない組は、100 円きざみなので必ずどちらかが取る)
        "one_sided_rate": result["one_sided_rate"],
        # 上限を低めに入れる買い手は得か。cut = 本当の上限から下げた割合(0 = 正直に入れる)
        "lowball": [{"cut": row["cut"], "no_deal_rate": row["no_deal_rate"], "gain_mean": row["gain_mean"],
                     "gain_when_agreed_mean": row["gain_when_agreed_mean"]} for row in c["lowball"]],
        # 円で見た得(出品価格ごと。合意した組の平均)。買い手 = 上限 − 合意額、売り手 = 合意額 − 最低価格
        "yen_by_price": [{"list_price": row["list_price"], "agreed": row["agreed"], "buyer_gain_yen_mean": row["buyer_gain_yen_mean"],
                          "seller_gain_yen_mean": row["seller_gain_yen_mean"]} for row in c["yen_by_price"]],
        "still_rate": result["still_rate"],                    # 2 往復目からの提示のうち、前の往復と同じ金額だった割合(限度に達して動けない往復)
        "guess_rate": secrecy["guess_rate"],                   # 合意のあと、買い手が最低価格を 1 回で言い当てられる割合
        "buyer_max_known_rate": result["buyer_max_known_rate"],  # 合意したとき、出品者が記録から買い手の上限を読み取れる割合
        # わざと不成立にして探る買い手が、最低価格を言い当てられる割合
        "probing": {"after_1_no_deal": probing["after_1_no_deal"]["guess_rate"],
                    "after_5_no_deals": probing["after_5_no_deals"]["guess_rate"]},
        # 進め方ごとの数字(バランスはいまの規則そのもの)。探る買い手の数字は進め方によらないので、ここには入れない
        "paces": [_pace(p, result if p == negotiation_rule.BALANCED else c["paces"][p]) for p in negotiation_rule.PACES],
    }


def _pace(key: str, r: dict) -> dict:
    return {"key": key, "label": negotiation_rule.PACES[key]["label"], "efficiency": r["efficiency"], "rounds_mean": r["rounds_mean"],
            "seller_share_mean": r["seller_share_mean"], "buyer_saving_mean": r["below_max_mean"],
            "guess_rate": r["floor_after_agreement"]["guess_rate"]}


@lru_cache(maxsize=1)
def summary() -> dict:
    """GET /ai/info に載せる形。ファイルが無い・読めない・いまの規則と違う規則で測った数字のときは {"available": False}。"""
    try:
        sim = json.loads(PATH.read_text(encoding="utf-8"))
        # 測ったときの規則と、いまの規則が同じか。規則の数字(往復の数・出発点・丸める単位・売り手の下げ幅・最後の位置など)と、
        # 決まった交渉の結果から作った指紋で比べる。位置の範囲だけを比べていたときは、ほかの数字を変えても古い成績を返した
        if sim["rule"] != {**negotiation_rule.constants(), "fingerprint": negotiation_rule.fingerprint()}:
            return UNAVAILABLE  # 規則を変えたのに測り直していない。古い数字を、いまの成績として見せない
        return {"available": True, "what": sim["what"], "runs_per_condition": sim["runs_per_condition"],
                "secrecy_runs_per_condition": sim["secrecy_runs_per_condition"],
                "conditions": [_condition(c, sim["after"]) for c in sim["conditions"]]}
    except Exception:
        return UNAVAILABLE

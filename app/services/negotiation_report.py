"""AI 同士の価格交渉の成績表(規則のシミュレーションの結果)を、画面に出す形にする。

数字の出どころは models_ml/negotiation_sim.json(scripts/simulate_negotiation.py が、規則を 1 万回ずつ回して書き出す)。
ここでは計算しない。価格予測の精度(models_ml/price_metrics.json)と同じで、「測った結果のファイルを読んで返す」だけ。
人の交渉のデータではなく、仮定(最低価格と上限の置き方)の上の数字。その説明も一緒に返す。
"""
import json
from functools import lru_cache
from pathlib import Path

from app.services import negotiation_rule

PATH = Path(__file__).resolve().parents[2] / "models_ml" / "negotiation_sim.json"
UNAVAILABLE = {"available": False}


def _side(result: dict) -> dict:
    """1 つの規則(直す前 / 直した後)の数字のうち、画面に出すもの。"""
    secrecy = result["floor_after_agreement"]
    return {
        "seller_share_mean": result["seller_share_mean"],  # 分け合える幅のうち、売り手が取った割合の平均
        "at_max_rate": result["at_max_rate"],              # 買い手の上限ちょうどの合意(買い手の得が 0 円)の割合
        "at_floor_rate": result["at_floor_rate"],          # 最低価格ちょうどの合意(売り手の得が 0 円)の割合
        "guess_rate": secrecy["guess_rate"],               # 合意のあと、買い手が最低価格を 1 回で言い当てられる割合
        "likely_candidates": secrecy["likely_median"],     # 合意のあと、買い手に残る有力な最低価格の候補の数(中央値)
        "buyer_max_known_rate": result["buyer_max_known_rate"],  # 合意したとき、出品者が記録から買い手の上限を読み取れる割合
        # 安全に反した合意(最低価格割れ・上限超え・出品価格超え・合意できない組での合意)の件数
        "unsafe": result["below_floor"] + result["above_max"] + result["above_list"] + result["agreed_when_infeasible"],
    }


@lru_cache(maxsize=1)
def summary() -> dict:
    """GET /ai/info に載せる形。ファイルが無い・読めない・いまの規則と違う規則で測った数字のときは {"available": False}。"""
    try:
        sim = json.loads(PATH.read_text(encoding="utf-8"))
        # 測ったときの規則と、いまの規則が同じか。規則の数字(往復の数・出発点・丸める単位・売り手の下げ幅・最後の位置)と、
        # 決まった交渉の結果から作った指紋で比べる。位置の範囲だけを比べていたときは、ほかの数字を変えても古い成績を返した
        if sim["rule"] != {**negotiation_rule.constants(), "fingerprint": negotiation_rule.fingerprint()}:
            return UNAVAILABLE  # 規則を変えたのに測り直していない。古い数字を、いまの成績として見せない
        conditions = []
        for c in sim["conditions"]:
            before, after, probing = c["results"][sim["before"]], c["results"][sim["after"]], c["probing"]
            conditions.append({
                "key": c["key"], "label": c["label"], "assumption": c["assumption"],
                "runs": after["runs"], "feasible": after["feasible"], "agreed": after["agreed"],
                "before": _side(before), "after": _side(after),
                # わざと不成立にして探る買い手が、最低価格を言い当てられる割合(直す前もいまも同じ規則の部分)
                "probing": {"after_1_no_deal": probing["after_1_no_deal"]["guess_rate"],
                            "after_5_no_deals": probing["after_5_no_deals"]["guess_rate"],
                            "seed_known": probing["after_1_no_deal_seed_known"]["guess_rate"]},
            })
        return {"available": True, "what": sim["what"], "runs_per_condition": sim["runs_per_condition"],
                "secrecy_runs_per_condition": sim["secrecy_runs_per_condition"],
                "settle_share": sim["rule"]["settle_share"], "conditions": conditions}
    except Exception:
        return UNAVAILABLE

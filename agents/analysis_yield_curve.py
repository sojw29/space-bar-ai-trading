"""NOVA's two US par yields. A curve is not an exchange signal or a forecast."""
from datetime import datetime, timezone, timedelta
import re

from agents import analysis_treasury as treasury
from agents.analysis_team import finding, identity, unavailable


_COUNTER = "국채 만기 간 차이만으로 다음 정책금리나 BTC의 방향을 예측할 수 없습니다."
_LIMIT = "미국 재무부 일별 자료입니다. 장중 실시간 금리와 실제 발표 시각은 확인하지 못했습니다."
_QUERY = re.compile(
    r"(?<!\d)(?:10|2)(?:년물?|y(?:ear)?)|미국채|미국|미?국채|미?재무부|treasury|yields?|ust|nova|"
    r"몇|bp|베이시스포인트|"
    r"수익률|금리차?|장단기|차이|스프레드|기울기|역전|만기|각각|기준일|기준|저장|이번|회의|기록|"
    r"비교|근거|수치|의미|한계|자료|언제|얼마|어떻게|어때|알려|보여|확인|설명|해줘|해주세요|"
    r"에게|에서|대한|인가요|나요|[의과와랑및은는이가을를도만좀줘해돼되나요야값물]|[^\w]"
)


def _stamp(ms):
    return datetime.fromtimestamp(ms/1000, timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def _fact(item):
    slope = item["slope_bps"]
    shape = "장기 금리 우위" if slope > 0 else "장단기 역전" if slope < 0 else "동일 금리"
    two, ten = (format(item[k], ".6f").rstrip("0").rstrip(".") for k in ("two_pct", "ten_pct"))
    spread = format(slope, "+.4f").rstrip("0").rstrip(".")
    return (f"미국 재무부 {item['date']} 기준 · 국채 2년물 {two}% · "
            f"10년물 {ten}% · 10년물 − 2년물 {spread}bp ({shape})")


def calculate(obs, base):
    """Preserve NY Fed and headline evidence, including their own gaps."""
    receipt = obs["inputs"].get("treasury")
    if (obs["agent"] != "NOVA" or obs["status"] != "CURRENT" or obs["symbol"] != "BTCUSDT"
            or obs["source"] != "BYBIT" or base["status"] == "ERROR"):
        return base
    if not treasury.valid(receipt, obs["close_ms"], obs["asof_ms"]):
        return unavailable("미국 재무부 기준일과 수신 시각을 검증하지 못했습니다.", error=True)
    item = treasury.metrics(receipt)
    fact = _fact(item)
    timing = (f"재무부 자료 갱신 {_stamp(item['updated_ms'])} KST · "
              f"서버 수신 {_stamp(item['received_ms'])} KST")
    # Keep the existing order of NY Fed answers. Only a genuine same-day
    # EFFR/SOFR pair can support their separate spread.
    return finding(base["summary"] if "spread_bps" in base["metrics"] else fact,
                   metrics=dict(base["metrics"], treasury=item),
                   evidence=[*base["evidence"], fact, timing], counter=[*base["counter"], _COUNTER],
                   scenarios=[*base["scenarios"], "다음 기준일에는 단기와 장기 중 어느 쪽이 더 움직였는지 대조합니다."],
                   invalid_if=[*base["invalid_if"], "수신 후 2시간이 지나거나 재무부 자료가 정정되면 재검토합니다."],
                   uncertainty=(base["uncertainty"] + " " if base["status"] == "PARTIAL" else "") + _LIMIT,
                   missing=[*base["missing"], "다른 기준일의 미국 국채 수익률과 당시 시장 예상치"],
                   family="MACRO", status="PARTIAL")


def check(row):
    """Recalculate even if a purported aggregate has a new opinion ID."""
    attached = "treasury" in row["input_ids"]
    if not attached and "treasury" not in row["metrics"]:
        return
    try:
        if row["agent"] != "NOVA" or not attached:
            raise ValueError()
        if row["status"] == "ERROR" and not row["metrics"] and not row["verifiable"]:
            return
        item = row["metrics"]["treasury"]
        receipt = {k:v for k,v in item.items() if k != "slope_bps"}
        if (row["status"] != "PARTIAL" or row["family"] != "MACRO" or row["direction"] != "WAIT"
                or row["market_status"] != "CURRENT" or row["source"] != "BYBIT" or row["symbol"] != "BTCUSDT"
                or not treasury.valid(receipt, row["close_ms"], row["asof_ms"])
                or identity(receipt) != row["input_ids"]["treasury"]
                or identity(treasury.metrics(receipt)) != identity(item)
                or row["evidence"][-2] != _fact(item) or row["counter"][-1] != _COUNTER):
            raise ValueError()
    except (ValueError, ArithmeticError, AttributeError, TypeError, LookupError):
        raise ValueError("INCONSISTENT_EVIDENCE") from None


def explain(row, text):
    if _QUERY.sub("", text):
        yield "저장한 미국 국채 2년물과 10년물의 같은 기준일 비교만 가능합니다. 다른 국가·만기·기간은 확인할 수 없습니다."
        return
    yield from row["evidence"][-2:]
    yield _LIMIT
    yield _COUNTER


def exchange(rows):
    """Issue a targeted challenge about the actual US curve, citing NOVA."""
    from agents.analysis_research_roles import ResearchAgent
    nova, devil = rows["NOVA"], rows["DEVIL"]
    if not devil["verifiable"] or not nova["verifiable"] or "treasury" not in nova["metrics"]:
        return []
    challenge = ResearchAgent("DEVIL").challenge(nova)
    reply = ResearchAgent("NOVA").respond(challenge, nova)
    question = f"{reply['evidence'][-2]} · 이 두 만기만으로 다음 정책금리와 BTC 방향을 판단할 수 있습니까?"
    response = f"{reply['evidence'][-1]} · {reply['counter'][-1]} {_LIMIT}"
    return [dict(speaker="DEVIL", target="NOVA", reference=challenge["reference"], text=question),
            dict(speaker="NOVA", target="DEVIL", reference=reply["reference"], text=response)]

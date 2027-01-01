"""NOVA's H.10 nominal broad dollar index, observed via FRED. No directional vote."""
from datetime import datetime, timedelta, timezone
from decimal import Context, Decimal, ROUND_HALF_UP, localcontext
import re

from agents import analysis_broad_dollar as series
from agents.analysis_team import finding, identity, unavailable


_COUNTER = "교역 상대국 가중치와 공표 시차 때문에 이 변화만으로 BTC 방향이나 자금 이동을 판단할 수 없습니다."
_LIMIT = "연준 H.10의 일별 관측값을 주간 단위로 확인합니다. DXY와 다른 지수이며 실시간 시세와 발표 시각은 확인할 수 없습니다."
_RECHECK = "다음 H.10 공표나 정정 시 또는 수신 후 2시간이 지나면 광의 달러지수를 다시 확인합니다."
_KST = timezone(timedelta(hours=9))


def label(item):
    return f"연준 H.10 · FRED DTWEXBGS · {item['previous']['date']} → {item['current']['date']}"


def lines(item):
    previous, current = item["previous"], item["current"]
    with localcontext(Context(prec=32, rounding=ROUND_HALF_UP)):
        first, last = Decimal(previous["value"]), Decimal(current["value"])
        change = format((last-first)*100/first, "+.4f")
    seconds, ms = divmod(item["received_ms"], 1000)
    when = datetime.fromtimestamp(seconds, _KST).strftime("%Y-%m-%d %H:%M:%S")
    return [f"{label(item)} · {previous['value']} → {current['value']}",
            f"명목 광의 달러지수 · 직전 관측 대비 {change}% · 서버 수신 {when}.{ms:03d} KST"]


def calculate(obs, base):
    if (obs["agent"] != "NOVA" or obs["status"] != "CURRENT" or obs["symbol"] != "BTCUSDT"
            or obs["source"] != "BYBIT" or base["status"] == "ERROR"):
        return base
    item = obs["inputs"]["broad_dollar"]
    if not series.valid(item, obs["close_ms"], obs["asof_ms"]):
        return unavailable("광의 달러지수의 관측일과 수신 기록을 검증하지 못했습니다.", error=True)
    facts = lines(item)
    return finding(base["summary"] if "spread_bps" in base["metrics"] else facts[1],
                   metrics=dict(base["metrics"], broad_dollar=item),
                   evidence=[*base["evidence"], *facts], counter=[*base["counter"], _COUNTER],
                   scenarios=[*base["scenarios"], "다음 관측에서 지수의 등락이 이어지는지 원달러 고시와 따로 비교합니다."],
                   invalid_if=[*base["invalid_if"], _RECHECK],
                   uncertainty=(base["uncertainty"]+" " if base["status"] == "PARTIAL" else "") + _LIMIT,
                   missing=[*base["missing"], "DXY 관측값과 공표 당시 BTC 반응"],
                   family="MACRO", status="PARTIAL")


def check(row):
    """Check even a newly hashed opinion before it can enter a review."""
    try:
        if (row["agent"] != "NOVA" or "broad_dollar" not in row["input_ids"] or row["direction"] != "WAIT"
                or row["source"] != "BYBIT" or row["market_status"] != "CURRENT" or row["symbol"] != "BTCUSDT"):
            raise ValueError()
        if row["status"] == "ERROR" and not row["verifiable"]:
            if any(row[k] != v for k, v in unavailable(row["missing"][0], error=True).items()):
                raise ValueError()
            return
        metrics = row["metrics"]
        item = metrics["broad_dollar"]
        if (row["status"] != "PARTIAL" or not row["verifiable"] or row["family"] != "MACRO"
                or not series.valid(item, row["close_ms"], row["asof_ms"])
                or identity(item) != row["input_ids"]["broad_dollar"]):
            raise ValueError()
        # These facts follow Fed rates and news. Other optional series each
        # append their own facts and both US releases share a single counter.
        ecb = len({"ecb_policy", "fx"}.intersection(metrics))
        bls = len({"cpi", "empsit"}.intersection(metrics))
        later = ecb + bool(bls) + ("treasury" in metrics)
        end = len(row["evidence"]) - 3*ecb - 2*(bls + ("treasury" in metrics))
        facts = lines(item)
        if (end < 2 or row["evidence"][end-2:end] != facts or row["counter"][-1-later] != _COUNTER
                or not later and "spread_bps" not in metrics and row["summary"] != facts[1]
                or _LIMIT not in row["uncertainty"] or _RECHECK not in row["invalid_if"]):
            raise ValueError()
    except (ValueError, TypeError, LookupError, ArithmeticError, AttributeError):
        raise ValueError("INCONSISTENT_EVIDENCE") from None


def exchange(rows):
    from agents.analysis_research_roles import ResearchAgent
    nova, devil = rows["NOVA"], rows["DEVIL"]
    if not (nova["verifiable"] and devil["verifiable"] and "broad_dollar" in nova["metrics"]):
        return []
    challenge = ResearchAgent("DEVIL").challenge(nova)
    reply = ResearchAgent("NOVA").respond(challenge, nova)
    sample, change = lines(reply["metrics"]["broad_dollar"])
    return [dict(speaker="DEVIL", target="NOVA", reference=challenge["reference"],
                 text=f"{sample} · 이 관측 구간과 지금의 BTC 마감 시각이 일치합니까?"),
            dict(speaker="NOVA", target="DEVIL", reference=reply["reference"],
                 text=f"{change} · {_LIMIT} {_COUNTER}")]


_TOPIC = re.compile(r"달러지수|달러인덱스|dtwexbgs|dxy|dollarindex")
_QUERY = re.compile(
    r"(?:nova(?:에게|야)?[,:]?)?(?:이번회의|저장된|이회차)?(?:직전관측대비)?"
    r"(?:(?:미국)?(?:연준|fred)?(?:h\.?10)?(?:의)?(?:명목)?(?:(?:광의)?달러지수|광의달러인덱스)|(?:fred)?dtwexbgs)"
    r"(?:의)?(?:직전관측대비)?(?:변화율|변화|등락률|관측일|근거|출처|수치)?"
    r"(?:은|는|이|가|을|를)?(?:얼마|검산|재계산|다시계산|설명|알려|보여|확인)?"
    r"(?:해줘|해주세요|해|야|인가요|입니까|줘|주세요|죠)?[?!？。.]*"
)


def explain(row, text):
    if not _TOPIC.search(text):
        return None
    if not _QUERY.fullmatch(text):
        return "요청한 지수·기간이나 조건은 확인할 수 없습니다. 연준의 명목 광의 달러지수와 직전 관측 대비 변화율만 지원합니다."
    if "broad_dollar" not in row["metrics"]:
        return "이 회차에는 연준 명목 광의 달러지수 자료가 없어 변화를 확인할 수 없습니다."
    return " ".join([*lines(row["metrics"]["broad_dollar"]), _LIMIT, _COUNTER])

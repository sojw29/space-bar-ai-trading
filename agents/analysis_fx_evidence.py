"""NOVA's USD/KRW cross from two EUR reference observations in one ECB receipt."""
from datetime import datetime, timedelta, timezone
from decimal import Context, Decimal, ROUND_HALF_UP, localcontext
import re

from agents import analysis_fx
from agents.analysis_team import finding, identity, unavailable


_KST = timezone(timedelta(hours=9))
_COUNTER = "한 통화쌍의 변화로 달러지수(DXY)나 BTC 방향을 예측할 수 없습니다."
_LIMIT = ("유럽중앙은행의 유로 기준 고시값으로 계산한 교차환율입니다. 실시간 시세가 아니며 "
          "고시 시각과 서버 수신 시각, BTC 봉 마감 시각은 다를 수 있습니다.")
_RECHECK = "다음 고시나 정정이 있거나 수신 후 2시간이 지나면 다시 확인합니다."


def label(item):
    return f"유럽중앙은행 · 원달러 기준환율 · {item['previous']['date']} → {item['current']['date']}"


def lines(item):
    """Keep the input strings. Round only once, for display, independently of caller context."""
    previous, current = item["previous"], item["current"]
    seconds, millis = divmod(item["received_ms"], 1000)
    stamp = datetime.fromtimestamp(seconds, _KST).strftime("%Y-%m-%d %H:%M:%S")
    out = []
    with localcontext(Context(prec=64, rounding=ROUND_HALF_UP)):
        for day in (previous, current):
            rate = Decimal(day["krw"]) / Decimal(day["usd"])
            out.append(f"ECB {day['date']} · 1 EUR = {day['usd']} USD = {day['krw']} KRW · 1 USD = {rate:.4f} KRW")
        # Exact cross products before division avoid changes caused by rounding
        # the two rates, including a signed residual when the ratios are equal.
        new = Decimal(current["krw"]) * Decimal(previous["usd"])
        old = Decimal(previous["krw"]) * Decimal(current["usd"])
        change = (new-old)*100/old
        out.append(f"원달러 기준환율 · 직전 고시 대비 {change:+.4f}% · 서버 수신 {stamp}.{millis:03d} KST")
    return out


def calculate(obs, base):
    if (obs["agent"] != "NOVA" or obs["status"] != "CURRENT" or obs["symbol"] != "BTCUSDT"
            or obs["source"] != "BYBIT" or base["status"] == "ERROR"):
        return base
    item = obs["inputs"]["fx"]
    if not analysis_fx.valid(item, obs["close_ms"], obs["asof_ms"]):
        return unavailable("유럽중앙은행 기준환율의 고시일과 수신 기록을 검증하지 못했습니다.", error=True)
    facts = lines(item)
    return finding(base["summary"] if "spread_bps" in base["metrics"] else facts[1],
                   metrics=dict(base["metrics"], fx=item), evidence=[*base["evidence"], *facts],
                   counter=[*base["counter"], _COUNTER],
                   scenarios=[*base["scenarios"], "다음 고시에서 원달러 교차환율의 변화를 다시 비교합니다."],
                   invalid_if=[*base["invalid_if"], _RECHECK],
                   uncertainty=(base["uncertainty"]+" " if base["status"] == "PARTIAL" else "") + _LIMIT,
                   missing=[*base["missing"], "고시와 같은 시각의 BTC 가격 반응" if "broad_dollar" in base["metrics"]
                            else "고시와 같은 시각의 BTC 가격 반응 및 달러지수"],
                   family="MACRO", status="PARTIAL")


def check(row):
    """Recompute the evidence used in review even for a newly hashed opinion."""
    try:
        if (row["agent"] != "NOVA" or "fx" not in row["input_ids"] or row["direction"] != "WAIT"
                or row["source"] != "BYBIT" or row["market_status"] != "CURRENT" or row["symbol"] != "BTCUSDT"):
            raise ValueError()
        if row["status"] == "ERROR" and not row["verifiable"]:
            failure = unavailable(row["missing"][0], error=True)
            if any(row[key] != value for key, value in failure.items()):
                raise ValueError()
            return
        item = row["metrics"]["fx"]
        if (row["status"] != "PARTIAL" or not row["verifiable"] or row["family"] != "MACRO"
                or not analysis_fx.valid(item, row["close_ms"], row["asof_ms"])
                or identity(item) != row["input_ids"]["fx"]):
            raise ValueError()
        # Each later US release/curve contributes two lines. BLS contributes
        # a single shared counterargument even if both releases were present.
        bls = len({"cpi", "empsit"}.intersection(row["metrics"]))
        curve = "treasury" in row["metrics"]
        end = len(row["evidence"]) - 2*(bls+curve)
        facts = lines(item)
        primary = not (bls or curve or "spread_bps" in row["metrics"])
        if (end < 3 or row["evidence"][end-3:end] != facts or primary and row["summary"] != facts[1]
                or row["counter"][-1-bool(bls)-curve] != _COUNTER
                or _LIMIT not in row["uncertainty"] or _RECHECK not in row["invalid_if"]):
            raise ValueError()
    except (ValueError, TypeError, LookupError, ArithmeticError, AttributeError):
        raise ValueError("INCONSISTENT_EVIDENCE") from None


def exchange(rows):
    nova, devil = rows["NOVA"], rows["DEVIL"]
    if not (nova["verifiable"] and devil["verifiable"] and "fx" in nova["metrics"]):
        return []
    from agents.analysis_research_roles import ResearchAgent
    challenge = ResearchAgent("DEVIL").challenge(nova)
    reply = ResearchAgent("NOVA").respond(challenge, nova)
    previous, current, change = lines(reply["metrics"]["fx"])
    return [dict(speaker="DEVIL", target="NOVA", reference=challenge["reference"],
                 text=f"{current} · {change} · 이 변화가 달러지수나 BTC 가격의 방향을 보여 줍니까?"),
            dict(speaker="NOVA", target="DEVIL", reference=reply["reference"],
                 text=f"{previous} · {_COUNTER} {_LIMIT}")]


_PAIR = r"(?:원/?달러|달러/?원|usd/?krw)"
_CURRENCY = r"(?:usd|eur|krw|jpy|cny|gbp|cad|aud|chf|hkd|sgd|nzd|inr)"
_KOREAN = r"(?:엔화?|유로화?|위안화?|파운드|달러|원화?)"
_TOPIC = re.compile(rf"환율|{_CURRENCY}[/_-]?{_CURRENCY}|{_KOREAN}[/·-]?{_KOREAN}")
# A generic NOVA summary may contain this cross or a NY Fed rate. It
# must not stand in for a different quote, a dollar index or ECB policy.
_OTHER = re.compile(
    r"달러인덱스|달러화|달러강세|달러약세|원화|위안|엔화|일본엔|파운드|(?<!이)유로(?!운|움)|"
    r"(?:한국|일본|중국|유럽|영국)(?:은행|중앙은행)?(?:기준|정책)?금리|한국은행|일본은행|중국인민은행|영란은행|"
    r"유럽중앙은행|ecb|외환|교차환|forex|(?<![a-z])fx(?![a-z])|"
    rf"(?<![a-z])(?:{_CURRENCY}|usdt|usdc)(?![a-z])"
)
_QUERY = re.compile(
    r"(?:nova(?:에게|야)?[,:]?)?(?:이번회의|저장된|이회차)?(?:ecb|유럽중앙은행)?(?:의)?"
    rf"(?:직전고시대비)?(?:{_PAIR}(?:의)?(?:기준)?(?:환율)?|(?:기준)?환율)"
    r"(?:의)?(?:직전고시대비)?(?:변화율|변동률|등락률|증감률|변화|고시일|근거|계산식|출처)?"
    r"(?:은|는|이|가|을|를)?(?:얼마|몇원|검산|재계산|다시계산|설명|알려|보여|확인)?"
    r"(?:해줘|해주세요|해|야|인가요|입니까|줘|주세요|죠)?[?!？。.]*"
)


def explain(row, text):
    if not _TOPIC.search(text) and not _OTHER.search(text):
        return None
    if not _QUERY.fullmatch(text):
        return ("요청한 통화쌍·기간이나 조건은 확인할 수 없습니다. "
                "저장된 원달러 기준환율과 직전 고시 대비 변화율만 확인할 수 있습니다.")
    if "fx" not in row["metrics"]:
        return "이 회차에는 환율 자료가 없어 판단을 보류합니다. 유럽중앙은행 고시를 수신한 뒤 새 회의가 필요합니다."
    return " ".join([*lines(row["metrics"]["fx"]),
                     "각 고시의 KRW를 USD로 나누고 반올림 전 값으로 변화율을 계산했습니다.", _LIMIT, _COUNTER])

"""NOVA's survey evidence. The release describes a month, not a BTC signal."""
from datetime import datetime, timedelta, timezone

from agents import analysis_bls
from agents.analysis_team import finding, identity, unavailable


_KEYS = ("cpi", "empsit")
_KST = timezone(timedelta(hours=9))
_LIMIT = "공개 가능 시각은 실제 게시 시각과 다를 수 있습니다. 예정일은 변경될 수 있습니다."
_COUNTER = "발표 전 시장 예상치와 같은 시점의 가격 반응이 없어 예상 밖의 변화나 BTC 방향을 판단할 수 없습니다."
_RECHECK = "정정 공지, 다음 발표 예정 시각 도달 또는 수신 후 2시간 경과 시 다시 확인합니다."


def fact(item):
    prefix = f"미국 노동통계국 · {item['period']} "
    if item["release"] == "cpi":
        current = item["monthly_sa_pct"]
        text = (prefix + f"CPI-U · 전월 대비 {current:+.1f}% (계절조정) · "
                f"전년 대비 {item['yearly_nsa_pct']:+.1f}% (계절조정 전)")
        # Compare only like-for-like monthly changes in this same release.
        # Do not backfill an older opinion from another vintage.
        if "previous_period" in item:
            previous = item["previous_monthly_sa_pct"]
            change = current - previous or 0.0
            text += f" · {item['previous_period']} 전월비 {previous:+.1f}% · 전월비 차이 {change:+.1f}%p"
        return text
    return (prefix + f"고용 · 비농업 고용 증감 {item['nonfarm_change']:+,d}명 · "
            f"실업률 {item['unemployment_pct']:.1f}%")


def timing(item):
    def stamp(key):
        seconds, millis = divmod(item[key], 1000)
        return datetime.fromtimestamp(seconds, _KST).strftime("%Y-%m-%d %H:%M:%S")+f".{millis:03d} KST"

    return (f"{item['issue']} · 공개 가능 {stamp('embargo_ms')} · 서버 수신 {stamp('received_ms')} · "
            f"다음 발표 예정 {stamp('scheduled_ms')}")


def _lines(receipts):
    return [text for key in _KEYS if key in receipts for text in (fact(receipts[key]), timing(receipts[key]))]


def calculate(obs, base):
    """Extend verified rates and news without changing the registered strategy."""
    if (obs["agent"] != "NOVA" or obs["status"] != "CURRENT" or obs["source"] != "BYBIT"
            or obs["symbol"] != "BTCUSDT" or base["status"] == "ERROR"):
        return base
    receipts = {k: obs["inputs"][k] for k in _KEYS if k in obs["inputs"]}
    if not receipts:
        return base
    if not all(analysis_bls.valid(k, v, obs["close_ms"], obs["asof_ms"]) for k, v in receipts.items()):
        return unavailable("미국 노동통계국 발표의 시점이나 수치를 검증할 수 없습니다.", error=True)
    evidence = _lines(receipts)
    missing = [m for m in base["missing"] if m not in (
        "기준 시각 이전의 통화정책·물가 발표 자료 또는 관련 기사", "공식 발표 시각·실측치·발표 전 예상치")]
    if "cpi" not in receipts:
        missing.append("이 회차에서 검증한 미국 CPI-U 발표")
    if "empsit" not in receipts:
        missing.append("이 회차에서 검증한 미국 고용 발표")
    if len(receipts) == 2 and receipts["cpi"]["period"] != receipts["empsit"]["period"]:
        missing.append("물가와 고용의 기준월이 달라 같은 달의 변화로 해석할 수 없습니다.")
    if "spread_bps" not in base["metrics"]:
        missing.append("같은 적용일의 뉴욕 연은 금리 쌍")
    uncertainty = (base["uncertainty"]+" " if base["status"] == "PARTIAL" else "") + _LIMIT
    return finding(base["summary"] if "spread_bps" in base["metrics"] else evidence[0],
                   metrics={**base["metrics"], **receipts}, evidence=[*base["evidence"], *evidence],
                   counter=[*base["counter"], _COUNTER],
                   scenarios=[*base["scenarios"], "다음 발표에서 기준월과 정정 내역을 확인한 뒤 같은 지표를 비교합니다."],
                   invalid_if=[*base["invalid_if"], _RECHECK], uncertainty=uncertainty,
                   missing=[*missing, "발표 직전 시장 예상치와 실제 발표 직후 BTC 반응"],
                   family="MACRO", status="PARTIAL")


def check(row):
    """Reconcile the structured values, input IDs and the words DEVIL quotes."""
    try:
        attached = set(_KEYS).intersection(row["input_ids"])
        reported = set(_KEYS).intersection(row["metrics"])
        if not (attached or reported):
            return
        if (row["agent"] != "NOVA" or row["source"] != "BYBIT" or row["market_status"] != "CURRENT"
                or row["symbol"] != "BTCUSDT" or row["direction"] != "WAIT"):
            raise ValueError()
        if row["status"] == "ERROR" and not row["metrics"] and not row["verifiable"]:
            return
        if attached != reported or row["status"] != "PARTIAL" or row["family"] != "MACRO":
            raise ValueError()
        for key in attached:
            item = row["metrics"][key]
            if (not analysis_bls.valid(key, item, row["close_ms"], row["asof_ms"])
                    or identity(item) != row["input_ids"][key]):
                raise ValueError()
        # The existing US Treasury extension appends its own pair last.
        lines = _lines(row["metrics"])
        curve = "treasury" in row["metrics"]
        end = len(row["evidence"]) - (2 if curve else 0)
        if (end < len(lines) or row["evidence"][end-len(lines):end] != lines
                or row["counter"][-2 if curve else -1] != _COUNTER
                or _LIMIT not in row["uncertainty"] or _RECHECK not in row["invalid_if"]):
            raise ValueError()
    except (ValueError, TypeError, LookupError, ArithmeticError, AttributeError):
        raise ValueError("INCONSISTENT_EVIDENCE") from None


def exchange(rows):
    nova, devil = rows["NOVA"], rows["DEVIL"]
    if not (nova["verifiable"] and devil["verifiable"] and set(_KEYS).intersection(nova["metrics"])):
        return []
    from agents.analysis_research_roles import ResearchAgent
    challenge = ResearchAgent("DEVIL").challenge(nova)
    reply = ResearchAgent("NOVA").respond(challenge, nova)
    quote = " · ".join(_lines(reply["metrics"])[::2])
    return [dict(speaker="DEVIL", target="NOVA", reference=challenge["reference"],
                 text=f"{quote} · 이 발표가 시장 예상을 벗어났고 BTC 방향을 바꾼 증거가 있습니까?"),
            dict(speaker="NOVA", target="DEVIL", reference=reply["reference"], text=f"{_COUNTER} {_LIMIT}")]

"""Two already effective ECB policy rows, available to NOVA in a frozen meeting."""
from datetime import datetime, timedelta, timezone
import re

from agents import analysis_policy_rates
from agents.analysis_team import finding, identity, unavailable


_KST = timezone(timedelta(hours=9))
_COUNTER = "유로 지역의 정책금리 변화만으로 미국 금리나 달러지수(DXY), BTC 방향 또는 다음 결정을 예측할 수 없습니다."
_LIMIT = ("유럽중앙은행(ECB)이 공시한 적용일은 의결일이나 발표일과 다를 수 있습니다. "
          "서버 수신 시각은 발표 시각을 뜻하지 않습니다.")
_RECHECK = "금리가 변경 또는 정정되거나 수신 후 2시간이 지나거나 유럽 현지 날짜가 바뀌면 다시 확인합니다."


def label(item):
    return f"유럽중앙은행 · 정책금리 · {item['previous']['date']} → {item['current']['date']}"


def lines(item):
    """Validated percent strings have two places. Their integer hundredths are basis points."""
    previous, current = item["previous"], item["current"]

    def change(key):
        bp = int(current[key].replace(".", "")) - int(previous[key].replace(".", ""))
        return f"{bp:+d}bp"

    seconds, millis = divmod(item["received_ms"], 1000)
    stamp = datetime.fromtimestamp(seconds, _KST).strftime("%Y-%m-%d %H:%M:%S")
    facts = [f"ECB 적용일 {day['date']} · 예금금리 {day['deposit']}% · "
             f"주요 재융자금리 {day['refinancing']}% · 한계대출금리 {day['lending']}%"
             for day in (previous, current)]
    facts.append(f"ECB 정책금리 · 직전 변경 대비 예금 {change('deposit')} · 주요 재융자 {change('refinancing')} · "
                 f"한계대출 {change('lending')} · 서버 수신 {stamp}.{millis:03d} KST")
    return facts


def calculate(obs, base):
    if (obs["agent"] != "NOVA" or obs["status"] != "CURRENT" or obs["symbol"] != "BTCUSDT"
            or obs["source"] != "BYBIT" or base["status"] == "ERROR"):
        return base
    item = obs["inputs"]["ecb_policy"]
    if not analysis_policy_rates.valid(item, obs["close_ms"], obs["asof_ms"]):
        return unavailable("유럽중앙은행 정책금리의 적용일과 수신 기록을 검증하지 못했습니다.", error=True)
    facts = lines(item)
    return finding(base["summary"] if "spread_bps" in base["metrics"] else facts[1],
                   metrics=dict(base["metrics"], ecb_policy=item), evidence=[*base["evidence"], *facts],
                   counter=[*base["counter"], _COUNTER],
                   scenarios=[*base["scenarios"], "다음 변경 시 예금·주요 재융자·한계대출 금리의 변동 폭을 각각 비교합니다."],
                   invalid_if=[*base["invalid_if"], _RECHECK],
                   uncertainty=(base["uncertainty"]+" " if base["status"] == "PARTIAL" else "") + _LIMIT,
                   missing=[*base["missing"], "정책 결정 직전의 시장 예상치와 발표 직후 BTC 가격 반응"],
                   family="MACRO", status="PARTIAL")


def check(row):
    """Check the quotes independently of a supplied opinion ID before allowing discussion."""
    try:
        if (row["agent"] != "NOVA" or "ecb_policy" not in row["input_ids"] or row["direction"] != "WAIT"
                or row["source"] != "BYBIT" or row["market_status"] != "CURRENT" or row["symbol"] != "BTCUSDT"):
            raise ValueError()
        if row["status"] == "ERROR" and not row["verifiable"]:
            failure = unavailable(row["missing"][0], error=True)
            if any(row[key] != value for key, value in failure.items()):
                raise ValueError()
            return
        metrics = row["metrics"]
        item = metrics["ecb_policy"]
        if (row["status"] != "PARTIAL" or not row["verifiable"] or row["family"] != "MACRO"
                or not analysis_policy_rates.valid(item, row["close_ms"], row["asof_ms"])
                or identity(item) != row["input_ids"]["ecb_policy"]):
            raise ValueError()
        # NY Fed and news precede policy. Both BLS releases share one counter.
        bls = len({"cpi", "empsit"}.intersection(metrics))
        fx, curve = "fx" in metrics, "treasury" in metrics
        end = len(row["evidence"]) - 3*fx - 2*(bls+curve)
        counter = -1 - fx - bool(bls) - curve
        facts = lines(item)
        primary = not (fx or bls or curve or "spread_bps" in metrics)
        if (end < 3 or row["evidence"][end-3:end] != facts or row["counter"][counter] != _COUNTER
                or primary and row["summary"] != facts[1]
                or _LIMIT not in row["uncertainty"] or _RECHECK not in row["invalid_if"]):
            raise ValueError()
    except (ValueError, TypeError, LookupError, ArithmeticError, AttributeError):
        raise ValueError("INCONSISTENT_EVIDENCE") from None


def exchange(rows):
    nova, devil = rows["NOVA"], rows["DEVIL"]
    if not (nova["verifiable"] and devil["verifiable"] and "ecb_policy" in nova["metrics"]):
        return []
    from agents.analysis_research_roles import ResearchAgent
    challenge = ResearchAgent("DEVIL").challenge(nova)
    reply = ResearchAgent("NOVA").respond(challenge, nova)
    previous, current, change = lines(reply["metrics"]["ecb_policy"])
    return [dict(speaker="DEVIL", target="NOVA", reference=challenge["reference"],
                 text=f"{current} · {change} · 이 변경이 미국 금리나 달러지수의 움직임을 설명합니까?"),
            dict(speaker="NOVA", target="DEVIL", reference=reply["reference"],
                 text=f"{previous} · {_COUNTER} {_LIMIT}")]


_BANK = r"(?:ecb(?:\(유럽중앙은행\))?|e\.c\.b\.?|유럽중앙은행(?:\(ecb\))?|유로존|유로지역)"
_POLICY = re.compile(r"금리|정책|예금|재융자|대출|이자|mro|dfr|mlf|rate")
# An unspecified facility or region cannot identify the NY Fed pair. The
# full ECB query below also requires an explicit institution or euro area.
_REGION = re.compile(r"유럽|유로권|(?<![a-z])eu(?![a-z])")
_FACILITY = re.compile(r"(?:정책|기준|예금|재융자|대출)금리")
_QUERY = re.compile(
    r"(?:nova(?:에게|야)?[,:]?)?(?:이번회의|저장된|이회차)?(?:직전변경대비)?"
    rf"{_BANK}(?:의)?(?:정책|기준|예금|주요재융자|한계대출)?금리(?:의)?"
    r"(?:직전변경대비)?(?:차이|변화|변동|증감|변동폭|변화폭|적용일|근거|출처)?"
    r"(?:은|는|이|가|을|를)?(?:얼마|몇(?:bp|%|퍼센트)|검산|재계산|다시계산|설명|알려|보여|확인)?"
    r"(?:해줘|해주세요|해|야|예요|에요|인가요|입니까|줘|주세요|죠)?[?!？。.]*"
)


def lending_question(text):
    """Only a complete read-only ECB query can contain the bound noun 한계대출금리."""
    return "한계대출금리" in text and _QUERY.fullmatch(text) is not None


def explain(row, text):
    """Keep ECB exchange-rate and NY Fed questions on their own answer paths."""
    if not re.search(_BANK, text) or not _POLICY.search(text):
        if "금리" in text and (_REGION.search(text) or
                (_FACILITY.search(text) and not re.search(r"미국|연방기금|뉴욕연은|effr|sofr", text))):
            return "요청한 국가나 금리 종류는 확인할 수 없습니다. 유로 지역은 ‘ECB 정책금리’로 질문하세요."
        return None
    if "ecb_policy" not in row["metrics"]:
        return ("이 회차에는 유럽중앙은행 정책금리 자료가 없어 수치를 확인할 수 없습니다. "
                "자료를 수신한 뒤 새 회의를 열어 주세요.")
    if not _QUERY.fullmatch(text) or ("차이" in text and "직전변경대비" not in text):
        return ("요청한 기간이나 조건의 수치는 확인할 수 없습니다. "
                "저장된 ECB 정책금리와 직전 변경 대비 차이만 비교할 수 있습니다.")
    return " ".join([*lines(row["metrics"]["ecb_policy"]), "금리 차이 0.01%p를 1bp로 계산했습니다.", _LIMIT, _COUNTER])

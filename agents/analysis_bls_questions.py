"""Read-only questions about two US BLS releases in one verified NOVA opinion."""
import re


_CPI = re.compile(r"cpi(?:-?u)?|(?<![실선현])(?:소비자)?물가(?!격)(?:지수|상승률)?|인플레이션")
_JOBS = re.compile(r"비농업(?:부문)?(?:고용)?|고용(?:동향|보고서)?|실업률|nfp")
_AGENCY = re.compile(r"bls|노동통계국")
_WHEN = re.compile(r"일정|언제|시각|시간|발표일|예정|몇시|날짜|다음.*발표")
# The only prior value in this receipt is the previous month's seasonally
# adjusted change. Keep comparison terms out of the general BLS grammar.
_MONTHLY_COMPARISON = re.compile(
    r"(?:nova(?:에게)?[,·:]?)?(?:미국|u\.?s\.?a?)?(?:bls|노동통계국)?"
    r"(?:cpi(?:-?u)?|소비자물가(?:지수|상승률)?)의?(?:전월대?비|mom)[를는]?"
    r"(?:직전(?:달|월)(?:과|와|대비))?(?:비교|차이)[를는]?"
    r"(?:알려|보여|설명해?|해)?(?:줘|주세요)?[?!？。.]*")
_WORDS = re.compile(
    r"nova|미국|u\.?s\.?a?|미노동부|노동부|한국시간|한국시각|kst|다음|이번|회의|회차|당시|기준월?|저장된?|"
    r"공식|발표일정|발표일시?|발표문?|공표|공개|가능|시점|예정|일정|일시|시각|시간|날짜|언제|몇시|일자|"
    r"전월대?비|전년(?:동월)?대?비|yoy|mom|증감|변화|변동|수치|자료|지표|통계|결과|근거|출처|"
    r"몇|퍼센트|얼마|어떻게|어때|알려|보여|확인|설명|요약|보고서?|각각|대해|주세요|"
    r"에게|에서|하고|인가요|입니까|뭐야|였어|였나요|[의과와랑및은는이가을를도만좀줘해돼되나요야값]|[?!？。.,·:/%]"
)
_LABELS = {"cpi": "물가 지표", "empsit": "고용 지표"}
_LIMIT = ("저장한 미국 소비자물가(CPI-U)와 비농업 고용·실업률만 확인할 수 있습니다. "
          "요청한 국가·기간이나 조건의 수치는 확인할 수 없습니다.")


def explain(row, text):
    """Never let a question about another country, period or forecast quote US data."""
    cpi = bool(_CPI.search(text))
    jobs = bool(_JOBS.search(text))
    agency = bool(_AGENCY.search(text))
    if re.search(r"pce|ppi|실업수당|신규실업|구인건수|jolts", text):
        return _LIMIT
    if not (cpi or jobs or agency):
        return None
    scope = _AGENCY.sub("", _JOBS.sub("", _CPI.sub("", text)))
    when = bool(_WHEN.search(text))
    # Only the CPI has month-over-month and year-over-year comparisons.
    # BLS reports a level for unemployment and a change for nonfarm jobs.
    if _MONTHLY_COMPARISON.fullmatch(text):
        if "previous_period" not in row["metrics"].get("cpi", {}):
            return ("이 회차에는 미국 CPI-U의 두 달 전월비가 함께 저장되지 않아 직전 달과의 차이를 확인할 수 없습니다. "
                    "두 수치가 함께 실린 발표문을 수신한 뒤 새 회의가 필요합니다.")
    elif _WORDS.sub("", scope) or ("다음" in text and not when):
        return _LIMIT
    if not cpi and re.search(r"전월|전년|yoy|mom", text):
        return _LIMIT
    if ("실업률" in text and not re.search(r"비농업|nfp", text)
            and re.search(r"증감|변화|변동", text)):
        return _LIMIT

    from agents.analysis_bls_evidence import fact, timing
    keys = ["cpi", "empsit"] if cpi == jobs else ["cpi" if cpi else "empsit"]
    metrics = row["metrics"]
    available = [metrics[k] for k in keys if k in metrics]
    parts = []
    if when:
        parts.append("미국 노동통계국의 회의 당시 공지 기준입니다. 실제 공표 시각과 다를 수 있습니다.")
        available.sort(key=lambda item: item["scheduled_ms"])
    for item in available:
        if when:
            parts.append("CPI-U" if item["release"] == "cpi" else "비농업 고용·실업률")
        else:
            parts.append(fact(item))
        parts.append(timing(item))
    if len({item["period"] for item in available}) > 1:
        parts.append("물가와 고용의 기준월이 달라 같은 달의 변화로 해석할 수 없습니다.")
    missing = "·".join(_LABELS[k] for k in keys if k not in metrics)
    if missing:
        parts.append(f"이 회차에는 {missing} 자료가 없어 수치와 방향을 판단할 수 없습니다. "
                     "해당 발표문을 수신한 뒤 새 회의가 필요합니다.")
    if available and not when:
        parts.append("이 자료만으로 발표 전 예상치나 BTC 가격 영향을 판단할 수 없습니다.")
    return " ".join(parts)

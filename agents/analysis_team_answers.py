"""Read-only Korean answers drawn from one private, already published round."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re

from agents import analysis_committee_direction as direction, analysis_entry_memory as entries
from agents import analysis_flow_depth, analysis_hunter_returns
from agents import analysis_paper_period as periods
from agents import analysis_whale_comparison as whale_comparison
from agents.analysis_meeting_purposes import requested
from agents.analysis_team import Agent, identity
from agents.analysis_team_review import _validated_round, check_confirmed_prints
from agents.analysis_team_roles import ROLES
from agents.analysis_research_roles import ResearchAgent
from agents.analysis_whale_share import describe_share, whale_share_question
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


CHANNELS = {
    "ORG": dict(label="전체 연구팀", members=list(ROLES)),
    "MARKET": dict(label="시장 분석실", members=["NOVA", "CHART", "WHALE", "PULSE", "FLOW", "HUNTER"]),
    "STRATEGY_DESK": dict(label="전략 연구실", members=["QUANT", "STRATEGY"]),
    "CONTROL": dict(label="리스크·감사실", members=["SHIELD", "DEVIL", "EXECUTOR", "AUDITOR"]),
    "OFFICE": dict(label="운영실", members=["ATLAS", "MEMORY", "SECRETARY"]),
}
_DEPTH_LABEL = "호가 잔량과 매수·매도 호가 차이"
_PERP_LABELS = ("펀딩비", "미결제약정", "표시가격과 지수가격의 괴리")
# Accept explicit BTCUSDT or an unqualified derivatives question. Do not guess the
# requested venue or instrument by treating unknown symbols as BTC.
_FLOW_WORDS = re.compile(
    r"btc(?:/?usdt)?|비트코인|bybit|바이비트|무기한|선물|flow|호가창?|오더북|orderbook|bid[/·-]?ask|"
    r"스프레드|spread|불균형|매수|매도|차이|잔량|수량|가격|최우선|최고|최저|5단계|양쪽|합계|규모|비율|"
    r"펀딩(?:비율|비|금리|률|율)?|funding(?:rate)?|미결제약정|o\.?i\.?|openinterest|(?:강제)?청산(?:통계|맵)?|liquidations?|"
    r"정산|예정|시간|주기|다음|8시간|평가액|표시가격|기준가|마크가격|지수가격?|지수|대비|괴리율?|markprice|indexprice|"
    r"테이커|체결량?|표본|거래량|거래소|수급|근거|분석|결과|자료|시장|기록|회의|회차|기준|현재|지금|이번|"
    r"마지막|최근|저장된|관측|시각|언제|몇|얼마야?|어떻게|어때|알려|보여|확인|설명|비교|요약|해줘|주세요|"
    r"에게|에서|대한|대해|하고|있어|인가요|입니까|뭐야|[의과와랑및은는이가을를도만좀줘해돼되나요값]|[^\w]"
)
# Only for direct questions about the stored execution sample. Unlike a
# ticker, this is a subset of one closed bar, not a rolling duration.
_PRINT_WORDS = re.compile(
    r"whale|taker|prints?|trades?|perp(?:etual)?|5분봉|직전|마감|확정된?|공개|일반|블록거래|제외|"
    r"대형|대규모|고래|크기|분포|중앙값|99백분위|최대|최소|건수?|총량|관찰|수신|수집|실패|누락|"
    r"왜|없어|없나요|부족|한계|이유|어디|출처|한테|대상|검증|해석|의미|보류|상태|근거|수치|위험|"
    r"계산|확인|검산|반대|의견|반박|대안|시나리오|불확실성|조건|얼마나|했어|" + _FLOW_WORDS.pattern
)
# Only for paired ticker answers. Do not expand the allowed venue, contract
# or period when accepting a natural-language comparison.
_CHANGE = re.compile(
    r"증감[률폭량]?|증가[율량]?|감소[율량]?|변화[율량폭]?|변동[률폭]?|추이|늘었|줄었|늘어났|줄어들었|"
    r"늘어난|줄어든|변했|변한|달라졌|바뀌었|직전|이전|앞선|지난봉|두시점"
)
_COMPARISON_WORDS = re.compile(
    _CHANGE.pattern + r"|관측값|시점|간격|얼마나|퍼센트|에비해|" +
    _FLOW_WORDS.pattern + r"|했|됐|었|하면|나요|어|서|지|보다|부터|봉|양|야"
)
# A quote difference is a percentage-point change, not a relative return,
# a settlement or the OI change already cited in the original opinion.
_FUNDING_MARKET = (r"(?:(?:bybit|바이비트)(?:의|에서)?)?"
                   r"(?:(?:btc(?:/?usdt)?|비트코인)(?:무기한)?(?:의)?)?")
_PRIOR_QUOTE = r"(?:직전|이전)관측(?:값)?(?:대비|에비해|과비교한|과비교해)?"
_RATE_NAME = r"(?:펀딩비율|펀딩률|펀딩율|펀딩금리|fundingrate)(?:의|이|은|는)?"
_QUOTE_SCOPE = (
    r"(?:flow(?:에게|한테)?)?"
    rf"(?:{_FUNDING_MARKET}(?:{_PRIOR_QUOTE})?|{_PRIOR_QUOTE}{_FUNDING_MARKET})"
)
_QUOTE_CHANGE = (
    r"(?:증감|변화|변동|차이)(?:폭)?(?:는|은|가|를|을)?"
    r"(?:얼마(?:야|인가요)?|알려줘|알려주세요|보여줘)?[.?？!]*"
)
_FUNDING_CHANGE = re.compile(_QUOTE_SCOPE + _RATE_NAME + _QUOTE_CHANGE)
_BASIS_CHANGE = re.compile(
    _QUOTE_SCOPE + r"(?:괴리율|(?:표시가격|마크가격)(?:과|·|및)지수가격(?:의)?괴리율?)(?:의|이|은|는)?" + _QUOTE_CHANGE
)
_RATE_COMPARISON = re.compile(rf"(?:{_RATE_NAME}|펀딩비|funding)(?:차이|비교)")
TASKS = ("ASK", "COUNTER", "GAPS", "CONDITIONS", "VERIFY")


def correlation_question(text):
    """Restrict correlation requests to the saved BTC research observation."""
    return any(word in text.casefold() for word in ("상관계수", "상관관계", "상관도", "상관성", "correlation"))


_PAIR_WORDS = re.compile(
    r"(?:btc|eth|sol)(?:/?usdt)?|이더리움|비트코인|솔라나|bybit|바이비트|quant|퀀트|피어슨|pearson|"
    r"상관계수|상관관계|상관도|상관성|correlation|5분봉?|20(?:쌍|개)|100분|단순|수익률|종가|표본|"
    r"기준|현재|최근|저장된|이번|회차|사이|간의|대비|비교|계산|분석|근거|결과|값|한계|의미|"
    r"알려|보여|설명|물어봐|확인|주세요|얼마야?|어때|어떻게|뭐야|인가요|있어|나와|해줘|"
    r"에게|한테|대해|대한|에서|하고|[의과와랑및은는이가을를도만좀줘해돼되나요간]|[^\w]"
)


def _correlations(row, text, wanted):
    # Never silently substitute BTC for an unsupported pair, venue or horizon.
    if _PAIR_WORDS.sub("", text) or (len(wanted) == 2 and "btc" not in text and "비트코인" not in text):
        yield ("요청한 조건의 상관계수는 제공하지 않습니다. "
               "‘BTC와 ETH의 5분 수익률 상관계수’처럼 Bybit BTC 기준으로 물어보세요.")
        return
    saved = {p["symbol"]: p for p in row["metrics"].get("correlations", [])} if row["verifiable"] else {}
    if not saved:
        yield "이 회차에 저장된 상관계수가 없습니다. 비교 종목 자료 수신 후 새 연구 분석을 요청하세요."
        return
    first = next(iter(saved.values()))
    start, end = (datetime.fromtimestamp(first[k] / 1000, timezone(timedelta(hours=9)))
                  for k in ("start_ms", "end_ms"))
    yield (f"Bybit BTCUSDT 기준 · {start:%Y-%m-%d %H:%M} ~ {end:%Y-%m-%d %H:%M} KST · "
           f"5분 단순 수익률 {first['samples']}쌍의 피어슨 상관계수입니다.")
    for symbol in wanted or ("ETHUSDT", "SOLUSDT"):
        item = saved.get(symbol)
        if not item:
            yield f"{symbol} · 같은 시각의 비교 자료가 없습니다."
        elif item["r"] is None:
            yield f"{symbol} · 수익률 변동이 부족해 계산할 수 없습니다."
        else:
            yield f"{symbol} r = {item['r']:+.4f}."
    yield "한 구간의 동행 정도만 비교합니다. 인과관계나 다음 가격 방향을 판단할 수 없습니다."


_CANDLE = re.compile(r"\d+(?:초|분|시간|일|주|개월|[mhdw])봉?|(?:초|분|시간|일|주|월|연)봉|[일주월]간")
_BUCKETS = {"5분봉": ("5m", 1), "15분봉": ("15m", 3), "1시간봉": ("1h", 12), "4시간봉": ("4h", 48)}
_CHART_STUDY = re.compile(
    r"(?P<sma>sma(?:\(\d+\)|\d+)?|\d+봉(?=(?:과|와|및|·)\d+봉(?:종가)?(?:단순)?이동평균)|"
    r"\d+봉(?:종가)?(?:단순)?이동평균선?|(?:단순)?이동평균선?(?:\(\d+\)|\d+봉?))|"
    r"(?P<rsi>rsi(?:\(14\)|14)?)|(?P<atr>atr(?:\(14\)|14)?)|(?P<adx>adx(?:\(14\)|14)?)|"
    r"(?P<macd>macd(?:\(12,26,9\))?)|(?P<bands>볼린저밴드)|(?P<vwap>vwap)|"
    r"(?P<trend>(?:20봉)?추세선)|(?P<breakout>돌파실패|이탈실패|지지선(?:과저항선)?|저항선(?:과지지선)?)"
)
_STUDY_WORDS = re.compile(
    r"chart|차트|비트코인|btc(?:/?usdt)?|최근|직전|마지막|이번|저장된|확정된?|닫힌|완료된?|"
    r"기준|얼마야?|어때|알려|보여|확인|다시계산|재계산|계산|검산|해줘|주세요|에게|에서|인가요|그리고|이랑|랑|및|"
    r"[와과의은는이가을를좀줘해돼나요]|[?？!.,·/]"
)
_CHART_WORDS = re.compile(
    r"chart|차트|비트코인|btc(?:/?usdt)?|최근|직전|마지막|이번|저장된|확정된?|닫힌|완료된?|"
    r"검산|다시계산|재계산|시가대비종가|기준|변화율|변동률|등락률|수익률|변화|마감|종료|시각|언제|몇|퍼센트|"
    r"얼마야?|어떻게|어때|알려|보여|확인|해줘|주세요|에게|에서|인가요|[의은는이가을를좀줘해돼나요]|[?？!.,%]"
)


def _chart_interval_request(text):
    # Even explicit 5m requests must check symbol, venue, parameters and
    # direction. Never fall back to all BTC metrics for a different market.
    return bool(_CANDLE.search(text) or _CHART_STUDY.search(text)
                or ("이동평균" in text and re.search(r"\d|가중|지수", text)))


def _outside_chart_market(row, text):
    # Free-form questions can skip both the interval and the indicator name.
    # Check market qualifiers before echoing the selected opinion or a parent.
    venue = r"(?:과거)?csv" if row["source"] == "CSV" else r"bybit|바이비트"
    rest = re.sub(venue, "", text)
    rest = re.sub(r"btc(?:/?usdt)?|비트코인|sma(?:20|50)?|risk_stop|long|short|wait|"
                  + "|".join(key.lower() for key in ROLES), "", rest)
    return bool(re.search(
        r"[a-z]|바이비트|바이낸스|오케이엑스|업비트|빗썸|코인베이스|현물|원화|유로|"
        r"이더리움|솔라나|리플|도지|에이다|아발란체|코인(?!시장)|나스닥|주식|주가", rest))


def _chart_bucket(data, row, text):
    """Cite stored bucket returns or calculate a requested study on the same data."""
    from agents.analysis_chart_studies import CLOSED_STUDIES, checked_bars, closed_studies, latest_studies
    from agents.analysis_team import _ms

    periods = _CANDLE.findall(text)
    # Consume all digits before checking the span. SMA200 cannot count as SMA20.
    requested = ["sma" + re.sub(r"\D", "", m[0]) if m.lastgroup == "sma" else m.lastgroup
                 for m in _CHART_STUDY.finditer(text)]
    if requested and not periods:
        periods = ["5분봉"]
    venue = r"(?:과거)?csv" if row["source"] == "CSV" else r"bybit|바이비트"
    words = re.sub(venue, "", _CANDLE.sub("", text))
    # With a named interval but no span, cite both averages in CHART's opinion.
    # The remaining words must still pass the same market and parameter checks.
    if periods and not requested and "이동평균" in words:
        words = re.sub(r"(?:단순)?이동평균선?", "", words, count=1)
        requested = ["sma20", "sma50"]
    extra = (_STUDY_WORDS.sub("", _CHART_STUDY.sub("", words)) if requested else _CHART_WORDS.sub("", words))
    if (len(periods) != 1 or periods[0] not in _BUCKETS or extra.strip() or len(requested) != len(set(requested))
            or (not requested and not re.search(r"변화율|변동률|등락률|수익률|마감|종료", words))
            or any(k.startswith("sma") and k not in CLOSED_STUDIES for k in requested)
            or (periods != ["5분봉"] and set(requested) - CLOSED_STUDIES.keys())):
        return ("요청한 주기와 조건의 수치를 확인할 수 없습니다. 기본 지표는 5분봉 기준입니다. "
                "BTCUSDT 확정봉의 변화율은 5분봉·15분봉·1시간봉·4시간봉 중 한 주기씩 질문하세요. "
                "종가 단순이동평균은 ‘5분봉 SMA20과 SMA50’처럼 질문하세요. "
                "MACD·ADX·볼린저밴드·VWAP·추세선·돌파 실패는 5분봉에서 확인할 수 있습니다. "
                "RSI와 ATR은 확정봉이 15개 이상 필요합니다. ‘15분봉 RSI와 ATR 알려줘’처럼 질문하세요.")
    label = periods[0]
    key, count = _BUCKETS[label]
    metrics = row["metrics"]
    change, end = metrics.get("change_"+key+"_pct"), metrics.get("close_"+key+"_ms")
    source = "과거 CSV" if row["source"] == "CSV" else "Bybit"
    if row["market_status"] == "DELAYED":
        source += " 지연 시세"
    if not row["verifiable"]:
        return f"이 회차의 5분봉을 검증하지 못해 {label} 지표 계산을 보류합니다."
    try:
        frozen = data["frame"]
        if "asof" in data and _ms(data["asof"]) != row["asof_ms"]:
            raise ValueError()
    except (ValueError, TypeError, LookupError, ArithmeticError, OSError):
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None
    if requested:
        if count == 1:
            end = row["close_ms"]
            n, result = latest_studies(frozen, row, requested)
        else:
            n, result = closed_studies(frozen, row, count, requested)
            if result is None:
                minimum = max(CLOSED_STUDIES[k] for k in requested)
                requirement = ("14주기 지표는 이전 종가를 포함해 최소 15개가 필요합니다." if minimum == 15 else
                               f"요청한 이동평균을 계산하려면 확정봉이 최소 {minimum}개 필요합니다.")
                return (f"{source} BTCUSDT · 확정 {label} {n}개만 있어 계산을 보류합니다. "
                        f"{requirement} 미완성 봉을 제외했습니다. 더 짧은 주기로 질문하세요.")
        at = datetime.fromtimestamp(end // 1000, timezone(timedelta(hours=9)))
        action = "개를 검산했습니다" if count == 1 else "개로 계산했습니다"
        return (f"{source} BTCUSDT · {at:%Y-%m-%d %H:%M} KST 마감 · 확정 {label} {n}{action}. {result}. "
                "기존 5분봉에서 나온 값이므로 투표에 중복 반영하지 않습니다.")
    bars = checked_bars(frozen, row)
    if count != 1 and end is None and change is None:
        return f"이 회차에는 완전한 {label}의 변화율이 없습니다. 미완성 봉은 사용하지 않습니다."
    try:
        from agents.analysis_team_signals import _pct
        close = row["close_ms"]
        stop = len(bars) - close // INTERVAL_MS % count
        if stop < count:
            raise ValueError()
        actual = _pct(bars[stop-count]["open"], bars[stop-1]["close"])
        if count == 1:
            end, change = close, actual
        if (type(end) is not int or type(change) not in (int, float)
                or end != close - close % (count * INTERVAL_MS) or end > row["asof_ms"]
                or bars[stop-1]["timestamp_ms"] + INTERVAL_MS != end
                or bars[stop-count]["timestamp_ms"] + count * INTERVAL_MS != end
                or change != actual):
            raise ValueError()
        at = datetime.fromtimestamp(end // 1000, timezone(timedelta(hours=9)))
    except (ValueError, TypeError, LookupError, ArithmeticError, OSError):
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None
    return (f"{source} BTCUSDT · {at:%Y-%m-%d %H:%M} KST 마감 · 마지막 확정 {label}의 "
            f"시가 대비 종가 변화율은 {change:+.8g}%입니다.")


def source_question(text):
    """Name requested series separately from similarly worded available figures."""
    # Expand stand-alone acronyms before removing spaces. BTC OI must not
    # disappear, while COIN and VOICE are not open interest requests.
    text = re.sub(r"(?<![a-z])o(?:\s*\.\s*)?i\.?(?![a-z])", "미결제약정", text.casefold())
    text = re.sub(r"(?<![a-z])nfp(?![a-z])", "비농업", text)
    text = "".join(text.split())
    if correlation_question(text):
        return "QUANT", "피어슨 상관계수"
    for agent, series in (
        ("FLOW", (
            (_DEPTH_LABEL, r"(?<![신번선암기])호가|오더북|orderbook|bid[/·-]?ask"),
            (_PERP_LABELS[0], r"펀딩|funding"),
            (_PERP_LABELS[1], r"미결제약정|openinterest"),
            (_PERP_LABELS[2], r"표시가격|기준가|마크가격|지수가격|괴리율|markprice|indexprice|"
                              r"(?<!달러)(?<!물가)(?<!선행)(?<!공포)(?<!심리)지수가(?!격)"),
            ("강제 청산 통계", r"강제청산|청산규모|청산맵|청산통계|liquidations?"),
        )),
        ("NOVA", (
            ("국채 수익률", r"국채|재무부|treasury|(?<![a-z])ust(?![a-z])|\d+년물"),
            ("달러 지수", r"달러지수|광의달러인덱스|dxy|dtwexbgs|dollarindex"),
            ("환율", r"환율|원/?달러|달러/?원|usd/?krw"),
            ("고용 지표", r"고용|실업률|비농업"),
            ("물가 지표", r"물가지수|소비자물가|생산자물가|물가상승률|cpi|pce"),
            ("공식 발표 일정", r"fomc|경제지표발표|발표일정|발표시각|경제캘린더"),
        )),
        ("WHALE", (("온체인 지갑 이동과 거래소 입출금", r"온체인|지갑이동|거래소(?:순)?(?:유입|유출)"),)),
    ):
        missing = [label for label, pattern in series if re.search(pattern, text)]
        if missing:
            return agent, "·".join(missing)
    if _CHART_STUDY.search(text) or (_CANDLE.search(text) and re.search(r"변화율|변동률|등락률|수익률|마감", text)):
        return "CHART", "확정봉"
    return None


def personal_fill(text):
    return (any(k in text for k in ("체결", "주문내역", "거래내역"))
            and any(k in text for k in ("개인", "모의", "내주문", "내거래", "내체결", "내매수", "내매도", "내가")))


_PERIODS = ("오늘", "어제", "이번달", "지난달", "이번주", "지난주", "그제", "그저께", "내일")

_CYCLE_TOPIC = r"손익|손실|수익|실현액|비용|청산|수수료|슬리피지|스프레드|주문|체결|매수|매도|미체결|보유|잔량"
_CYCLE = re.compile(
    r"(?:memory(?:에게|한테)?)?(?:(?P<archive>당시보관함기준)(?:7[인명]|v26)"
    r"|(?:개인)?(?:모의)?(?:원장(?:에서)?)?(?:7[인명]|v26)?)제출"
    r"(?:(?:번호)?#([1-9][0-9]{0,8})번?|(?:번호)?([1-9][0-9]{0,8})번|번호([1-9][0-9]{0,8}))"
    r"(?:의|에서|은|는)?(?:개인)?(?:모의)?(?:매매|거래|매수|매도|체결|청산|실현|순|비용후)?"
    rf"(?:{_CYCLE_TOPIC}|주문(?:거부(?:사유|이유)|(?:사전)?심사)|매도(?:사유|이유|잔량과수수료|수수료와잔량))"
    r"(?:결과|상태|내역|금액|량)?(?:이|가|은|는|을|를)?"
    r"(?:어때|얼마야?|얼마인가요|뭐야|보여줘|알려줘|확인해줘|보여주세요|알려주세요)?[?？.!。]*"
)


def _paper_lookup(question):
    """Only an explicit single submission, retaining spaces between digits."""
    text = "".join(question.casefold().split())
    if "매수" in text and "매도" in text:
        return None, False
    match = _CYCLE.fullmatch(text)
    if match and not re.search(r"\d\s+\d", question):
        return int(match[2] or match[3] or match[4]), bool(match["archive"])
    return None, False


def paper_submission(question):
    return _paper_lookup(question)[0]


def _cycle_question(text):
    # Unsupported scopes must not silently turn into the latest profit,
    # buy or six-candle forecast. Unqualified summaries keep their scope.
    # Joining Korean tokens must not turn '전체 결과' into a fill ('체결').
    text = re.sub(r"전체(?=결과|결론)", "", text)
    if not re.search(_CYCLE_TOPIC + r"|개인|원장|모의거래|정산", text):
        return False
    # A LOSS or POSITION meeting title alone does not request a paper cycle.
    if requested(text) and not re.search(r"제출|손익|개인|원장|청산|수수료|슬리피지", text):
        return False
    return (bool(re.search(r"제출|#|＃|번호|\d번", text)) or
            bool(re.search(r"개인|모의|손익|손실|수수료|슬리피지", text)) and
            (any(p in text for p in _PERIODS) or bool(re.search(r"\d(?:년|월|일|주|시간)", text))))


def _describe_sale(number, sale, sold):
    reason = sale["exit_reason"]
    why = "사용자 전량 매도 요청" if reason == "USER_EXIT" else entries._CANCEL[reason]
    status = entries._STATUS[sale["status"]]
    when = datetime.fromtimestamp(sale["recorded_ms"]/1000, timezone(timedelta(hours=9)))
    text = (f'7인 제출 #{number} · 최근 매도 #{sale["seq"]} · {why} · {status}. '
            f'체결량 {sale["filled"]:.10g} BTC, 잔량 {sale["remaining"]:.10g} BTC, '
            f'매도 수수료 {sale["fees"]:.10g} USDT. 기록 #{sale["event_seq"]} · '
            f'{when:%Y-%m-%d %H:%M:%S} KST. ')
    if sale["count"] > 1:
        text += (f'매도 주문 {sale["count"]}건(기한 만료 {sale["expired"]}건) · '
                 f'누적 매도 체결량 {sold:.10g} BTC · 누적 매도 수수료 {sale["total_fees"]:.10g} USDT. ')
    return text


def _slot_reason(detail):
    from agents.analysis_team_controls import _REASONS

    reasons = " · ".join(_FAILURES.get(key) or _REASONS[key] for key in detail["reasons"])
    label = f'{detail["agent"]} 거부 기록 #{detail["seq"]} · {reasons}.'
    if "MISSING_LEDGER" in detail["reasons"]:
        label += " 당시 공개 관측 원장을 확인할 수 없었던 원인은 기록만으로 구분할 수 없습니다."
    return label


def _screening_answer(screening, detail=None):
    from agents.analysis_team_controls import _REASONS

    if not screening:
        return "제출 당시 사전 심사 근거를 확인할 수 없습니다. 주문 거부로 단정하지 않습니다."
    reason = screening["reason"]
    if reason == "READY":
        message = "제출 당시 사전 심사 통과."
        block = screening.get("block")
        if detail and block and detail["seq"] == block["seq"]:
            message += " 같은 마감 봉의 진입 제한 · " + _slot_reason(detail)
        elif block:
            cause = "선행 매수" if block["reason"] == "USED" else "SHIELD 거부 기록"
            message += f' 같은 마감 봉의 진입 제한 · {cause} #{block["seq"]}.'
        else:
            message += " 제출 당시 진입 제한 기록은 없습니다."
    elif reason == "PAPER_STALE":
        message = "제출 당시 사전 심사에 필요한 시세를 확인할 수 없었습니다."
    else:
        labels = dict(_REASONS, ORDER_PENDING="대기 주문 존재", POSITION_OPEN="기존 포지션 보유로 추가 매수 금지")
        reasons = ", ".join(labels[r] for r in screening["reasons"])
        # check_entry runs the observer controls before the owner's book.
        # Identical detail codes need not describe the same balance.
        origin = ""
        if reason == "SHIELD_VETO":
            origin = "SHIELD 거부 · 공개 관측 원장 · "
        elif reason == "MISSING_LEDGER":
            origin = "공개 관측 원장 · "
        elif reason in ("POSITION_OPEN", "ORDER_PENDING", "DAILY_STOP", "DRAWDOWN_HALT",
                        "INVALID_LEDGER", "CAPACITY_REJECTED", "EXPOSURE_REJECTED"):
            origin = "개인 모의 원장 · "
        message = f"제출 당시 사전 심사에서 진입 제한 · {origin}{reasons}."
    return message + " 실제 주문 요청 여부나 사용자 의도는 이 심사만으로 알 수 없습니다."


def _cycle_answer(data, agent, question, history):
    from agents.analysis_trade_review import submission_cycle

    number, archive = _paper_lookup(question)
    if agent != "MEMORY" or number is None:
        return ("개인 모의 원장은 MEMORY에게 ‘7인 제출 #번호의 청산 손익은?’처럼 "
                "제출 번호 하나만 지정해 직접 질문하세요.")
    text = "".join(question.split())
    screening = "주문" in text and "매도" not in text
    result = submission_cycle(history.events, history.round_seq, data, number,
                              screening=screening, archive=archive) if history else None
    if not result:
        if archive:
            return "당시 보관함에서 기준 봉 마감 전 검증 가능한 해당 7인 제출을 확인할 수 없습니다."
        return "이 회차의 기억과 기준 봉 마감 전 개인 모의 원장에서 해당 제출을 확인할 수 없습니다."
    item, buy = result["item"], result["buy"]
    cutoff = min(data["frame"]["close_ms"], data["frame"]["asof_ms"])
    stamp = datetime.fromtimestamp(cutoff/1000, timezone(timedelta(hours=9)))
    intro = f'개인 모의 원장 · {stamp:%Y-%m-%d %H:%M} KST 마감 전 기록 기준. '
    if archive:
        intro = "당시 보관함 기준 · " + intro
    if screening and not buy:
        intro += f'7인 제출 #{number}에는 연결된 주문이 없습니다. '
        decision = {"WAIT": "관망", "SHORT": "하락"}.get(item.get("decision"))
        if decision:
            return (intro + f"제출 당시 COMMANDER의 최종 판단은 {decision}입니다. "
                    "상승 판단일 때만 모의 매수를 검토하므로 이 제출은 심사 대상이 아닙니다.")
        check = item.get("screening")
        detail = None
        if check and check.get("block", {}).get("reason") == "SHIELD_VETO":
            from agents.analysis_paper_session import slot_veto

            # This particular submission cannot cite a later vote, even
            # one with the same millisecond timestamp as the screening.
            event = history.events[number-1]
            detail = slot_veto(history.events[:number-1], event["data"]["close_ms"], event["created_ms"])
        return intro + _screening_answer(check, detail)
    if screening and ("거부" in text or "심사" in text):
        return intro + "매수 요청이 접수됐습니다. " + entries.describe(dict(buy, submission=number))
    selling = "매도" in text
    if selling:
        if not result["sale"]:
            return intro + f'7인 제출 #{number}에 연결된 매도 주문이 없습니다.'
        intro += _describe_sale(number, result["sale"], item["sold"])
    elif buy is None:
        return intro + f'7인 제출 #{number}에는 연결된 주문이 없어 손익을 계산하지 않습니다.'
    # A partial buy can already be held, sold or closed. Its unfilled
    # remainder belongs to the order and cannot be inferred from holdings.
    elif buy["remaining"] or "매수" in text:
        intro += entries.describe(dict(buy, submission=number))
        if buy["remaining"]:
            intro += " 미체결분에는 손익을 매기지 않습니다."
        if not item["bought"]:
            return intro
        intro += " "
    else:
        intro += f'7인 제출 #{number} · 매수 #{buy["seq"]} · 체결량 {item["bought"]:.10g} BTC. '
    if selling:
        intro += "매수·매도 합산 기준 · "
    closed = result["settlement"]
    if closed:
        return (intro + f'전량 청산 기록 #{closed["sync_seq"]} · 비용 전 {closed["gross"]:+.9g} USDT · '
                f'비용 후 실현 순손익 {closed["net"]:+.9g} USDT. 수수료 {closed["fees"]:.9g} · '
                f'스프레드 {closed["spread"]:.9g} · 슬리피지 {closed["slippage"]:.9g} USDT가 반영됐습니다.')
    status = "매도 진행 중" if item["state"] == "EXITING" else "보유 중"
    return (intro + f'{status} · 보유량 {item["held"]:.10g} BTC · 누적 수수료 {item["fees"]:.9g} USDT. '
            + (result["partial"] or "전량 청산 전이라 최종 손익은 미확정입니다."))


def _specific_meeting(text):
    return bool(re.search(r"#|\d", text) or any(k in text for k in _PERIODS) or requested(text))


def meeting_query(text):
    if requested(text) and (re.search(r"#|\d번", text) or any(k in text for k in (
            "최근", "지난", "직전", "이전", "과거", "결과", "결론", "어제", "맞았"))):
        return True
    return "회의" in text and (_specific_meeting(text) or any(k in text for k in (
        "최근", "지난", "직전", "이전", "과거", "유사", "같은국면", "비슷한", "전회의")))


_REGIMES = {"UP": "상승장", "DOWN": "하락장", "RANGE": "횡보장"}
_VERDICTS = {"WAIT": "관망", "HALTED": "중지", "RISK_LIMIT": "위험 한도 초과",
             "INSUFFICIENT": "자료 부족", "MORE_ANALYSIS": "추가 분석"}


def seven_query(text):
    """A 7-person submission is distinct from the 15-person research committee."""
    return (direction.SEVEN_TEAM.search(text) is not None
            and any(key in text for key in ("회의", "제출", "평가", "결과", "맞았", "적중", "판단", "성과")))


def _seven(data, row, text, history=None):
    """Resolve the original submission first, then its own frozen price receipt."""
    from agents.analysis_audit_stats import valid_memory
    from agents.historical_ohlcv_quality_v244 import INTERVAL_MS

    unavailable = "이 회차의 기억에서 해당 7인 제출과 사후 평가를 확인할 수 없습니다."
    records = data.get("frame", {}).get("inputs", {}).get("memory")
    if (not row["verifiable"] or type(records) is not list
            or row["input_ids"].get("memory") != identity(records)):
        yield unavailable
        return
    if any(k in text for k in ("15인", "15명", "유사", "비슷", "같은국면")):
        yield "비교와 기간 집계는 지원하지 않습니다. 7인 제출 번호 하나를 지정하세요."
        return
    periods = [key for key in _PERIODS if key in text]
    if len(periods) > 1 or (periods and periods[0] not in ("오늘", "어제")):
        yield "기간은 분석 시점의 한국 시간 기준으로 오늘 또는 어제 하루만 지정하세요."
        return
    # Only an unnumbered question may fall back to the latest submission.
    # Preserve digit boundaries and reject extra IDs or a partial number.
    subject = direction.SEVEN_TEAM.sub(" ", text.casefold())
    label = re.search(r"(?<![#\d.+-])(?:#([1-9][0-9]{0,8})번?|([1-9][0-9]{0,8})번)(?![\da-z])", subject)
    remainder = subject if not label else subject[:label.start()] + subject[label.end():]
    if (re.search(r"#|\d", remainder) or (not label and "번호" in subject)
            or (label and re.search(r"(?:평가|감사|검토|주문|정산)(?:기록)?(?:번호)?$", subject[:label.start()].rstrip()))):
        yield "번호를 지정하려면 ‘7인 제출 #번호’로 질문하세요. 평가 번호로는 제출을 확인할 수 없습니다."
        return
    number = int(label[1] or label[2]) if label else None
    zone = timezone(timedelta(hours=9))
    cutoff = min(row["close_ms"], row["asof_ms"])
    today = datetime.fromtimestamp(row["asof_ms"]/1000, zone).date()
    frozen = records
    if history is not None and row["source"] == "BYBIT":
        day = today - timedelta(days=int(periods[0] == "어제")) if periods else None
        records, number = history.submissions(data, number, day)
    candidates = {}
    for item in records:
        if (type(item) is not dict or item.get("kind") != "SUBMIT"
                or item.get("source") != row["source"] or item.get("symbol") != row["symbol"]
                or item.get("decision") not in ("LONG", "SHORT", "WAIT")
                or any(type(item.get(k)) is not int or item[k] <= 0 for k in ("seq", "created_ms", "close_ms"))
                or item["close_ms"] % INTERVAL_MS or not item["close_ms"] <= item["created_ms"] < cutoff):
            continue
        if number is not None and item["seq"] != number:
            continue
        day = datetime.fromtimestamp(item["created_ms"]/1000, zone).date()
        if periods and (today-day).days != (1 if periods[0] == "어제" else 0):
            continue
        if candidates.setdefault(item["seq"], item) != item:
            yield unavailable
            return
    if not candidates:
        yield unavailable
        return
    target = candidates[max(candidates)]
    published = datetime.fromtimestamp(target["created_ms"]/1000, zone)
    side = target["decision"]
    label = {"LONG": "상승", "SHORT": "하락", "WAIT": "관망"}[side]
    yield f'7인 제출 #{target["seq"]} · {published:%Y-%m-%d %H:%M:%S} KST · COMMANDER {label}.'
    if target not in frozen:
        yield "저장된 평가와 당시 보관함의 원본 제출을 대조했습니다."
    receipts = [r for r in records if valid_memory(r, cutoff) and r["subject_seq"] == target["seq"]]
    if (len(receipts) != 1 or receipts[0]["subject_kind"] != "SUBMIT"
            or receipts[0]["published_ms"] != target["created_ms"]
            or any(receipts[0][k] != target[k] for k in ("source", "symbol", "close_ms", "decision"))):
        yield "기준 봉 마감 전 이 제출에 연결된 사후 평가를 확인할 수 없습니다."
        return
    receipt, move = receipts[0], receipts[0]["change_pct"]
    yield f'평가 #{receipt["seq"]} · 발표 다음 5분봉부터 6개 확정봉의 BTC 가격 변동은 {move:+.5g}%입니다.'
    if side == "WAIT":
        yield "관망 의견은 방향 적중 여부를 판정하지 않습니다."
    elif (side == "LONG" and move > 0) or (side == "SHORT" and move < 0):
        yield "해당 구간의 가격 방향과 일치했습니다."
    else:
        yield "해당 구간의 가격 방향과 일치하지 않았습니다."
    yield "가격 변동과 개인 모의 매매 손익은 별도로 평가합니다."


def _committee(data, row, text, history=None, *, archive=False):
    """Cite a saved chair conclusion. Never substitute another round's evaluation."""
    from agents.analysis_audit_stats import valid_memory
    from agents.analysis_review_memory import _LIMIT, describe, valid

    similar = any(w in text for w in ("같은국면", "비슷한", "유사"))
    purposes = requested(text)
    if len(purposes) > 1:
        yield "여러 목적의 비교는 지원하지 않습니다. 회의 목적을 하나만 지정하세요."
        return
    # The displayed number is a REVIEW sequence, never a FINISH, SUBMIT
    # or AUDIT sequence. Reject other identifiers rather than guessing.
    # These two purpose names do not end in 회의. Normalize the label only
    # after capturing the purpose, so a number cannot select a different type.
    subject = re.sub(r"(?:정기)?시장브리핑|월간투자위원회", "회의", text)
    subject = re.sub(r"(?<![#\d])15(?:인|명)", "", subject)
    label = re.search(r"(?<![#\d.-])([1-9][0-9]{0,8})번회의|"
                      r"회의(?:번호)?(?:#([1-9][0-9]{0,8})번?|([1-9][0-9]{0,8})번)(?![\da-z])", subject)
    remainder = subject if not label else subject[:label.start()] + subject[label.end():]
    if re.search(r"#|\d|회의번호", remainder):
        yield "종료된 15인 회의 번호 하나를 ‘회의 #2’ 또는 ‘2번 회의’ 형식으로 지정하세요."
        return
    number = int(next(part for part in label.groups() if part)) if label else None
    if label and re.match(r"[이가은는을를]?(?:말고|제외|빼고|아니고|아닌(?!가|지))", subject[label.end():]):
        yield "회의 제외 조건은 지원하지 않습니다. 확인할 회의 번호 하나를 지정하세요."
        return
    if number is not None and re.search(r"이더리움|솔라나|리플(?!레이)|[a-z]",
                                        re.sub(r"btc(?:usdt)?|memory|bybit|kst", "", text)):
        yield "회의 번호로 조회할 수 있는 시장은 Bybit BTCUSDT입니다."
        return
    periods = [key for key in _PERIODS if key in text]
    if len(periods) > 1 or (periods and periods[0] not in ("오늘", "어제")):
        yield "기간은 분석 시점의 한국 시간 기준으로 오늘 또는 어제 하루만 지정하세요."
        return
    kst = timezone(timedelta(hours=9))
    cutoff = min(row["close_ms"], row["asof_ms"])
    day = datetime.fromtimestamp(row["asof_ms"]/1000, kst).date()
    records = data.get("frame", {}).get("inputs", {}).get("memory", [])
    if not archive and (not row["verifiable"] or type(records) is not list
                        or row["input_ids"].get("memory") != identity(records)):
        yield "이 회차의 저장된 검토 자료와 출처를 대조할 수 없습니다."
        return
    recovered = False
    # A retained assessment can name its own evicted verdict. A generic
    # question cannot look beyond the selected round's frozen memory.
    if number is not None and history is not None and (archive or (
            len(records) == _LIMIT and any(r.get("subject_kind") == "REVIEW"
                                          and r.get("subject_seq") == number for r in records))):
        review, score, recovered = history.retained_review(data, number, archive=archive)
        if archive or recovered:
            records = [item for item in (review, score) if item is not None]
    reviews, audits = {}, {}
    for item in records:
        if valid_memory(item, cutoff) and item["subject_kind"] == "REVIEW":
            audits[item["subject_seq"]] = item
        elif valid(item, cutoff):
            if purposes and purposes[0] not in item.get("purposes", ()):
                continue
            finished = datetime.fromtimestamp(item["finished_ms"]/1000, kst)
            if number is not None and item["seq"] != number:
                continue
            if periods and (day - finished.date()).days != (1 if "어제" in periods else 0):
                continue
            reviews[item["seq"]] = item
    if not reviews:
        if archive:
            yield "당시 보관함에서 해당 번호의 종료된 15인 회의를 확인할 수 없습니다."
            return
        if purposes:
            yield "이 회차의 기억에서 목적과 조회 조건이 일치하는 종료된 15인 검토를 찾지 못했습니다. 목적이 기록되지 않은 회의는 제외합니다."
            return
        yield "해당 조건으로 종료된 15인 검토를 이 회차의 기억에서 찾지 못했습니다."
        return
    metrics, _ = describe(reviews, audits)
    target = metrics.get("committee_similar" if similar else "committee_last")
    if not target:
        yield "이번 회차의 기억에서 같은 시장 국면의 종료된 연구 회의를 찾지 못했습니다."
        return
    stamp = datetime.fromtimestamp(target["finished_ms"]/1000, kst)
    regime = _REGIMES[target["regime"]]
    decision = _VERDICTS[target["decision"]]
    veto = "거부권 발동" if target["shield_veto"] else "거부권 미발동"
    if archive:
        yield "당시 보관함 기준 ·"
    elif recovered:
        yield "저장된 평가와 당시 보관함의 회의 원본을 대조했습니다."
    yield (f'연구 검토 {target["seq"]}번 · {stamp:%Y-%m-%d %H:%M:%S} KST 종료 · '
           f'{regime} · {decision} · SHIELD {veto}.')
    if similar:
        yield (f'현재와 같은 국면의 종료 기록은 {metrics["similar_count"]}건입니다. '
               '같은 봉의 재소집은 독립된 표본이 아닙니다.')
    if target["audit_seq"] is None:
        from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as interval
        published = reviews[target["seq"]]["created_ms"]
        end_ms = (published // interval + 7) * interval
        end = datetime.fromtimestamp(end_ms/1000, kst)
        scope = "당시 보관함" if archive else "이 회차의 기억"
        yield f"{scope}에는 해당 검토의 사후 평가가 아직 없어 예측 적중 여부를 판단할 수 없습니다."
        if cutoff < end_ms:
            yield f"발표 다음 봉부터 6개 봉이 마감되는 {end:%Y-%m-%d %H:%M} KST 이후 평가할 수 있습니다."
        elif cutoff == end_ms:
            yield "평가 구간이 이 회차의 기준 봉에서 끝났습니다. 같은 시각 이후의 평가 기록은 다음 봉부터 확인할 수 있습니다."
        else:
            yield f"평가 구간은 {end:%Y-%m-%d %H:%M} KST에 끝났습니다. 사후 평가에서 해당 검토 번호의 기록을 확인하세요."
    else:
        start = datetime.fromtimestamp(target["start_ms"]/1000, kst)
        end = datetime.fromtimestamp(target["end_ms"]/1000, kst)
        yield (f'연결된 평가 기록 {target["audit_seq"]}번 · 원본 {target["seq"]}번 발표 후 '
               f'{start:%Y-%m-%d %H:%M}~{end:%Y-%m-%d %H:%M} KST에 확정된 5분봉 6개에서 '
               f'BTC 가격이 {target["change_pct"]:+.5g}% 변했습니다.')
        yield ("방향 적중 여부를 판정하지 않습니다. "
               "가격 변동을 개인 매매 손익이나 투표 가중치에 반영하지 않습니다.")


def _opinions(data, review):
    """Check references against frozen facts without revealing inputs or calling a service."""
    try:
        rows = _validated_round(data["opinions"])
        sample = rows["ATLAS"]
        if any(data.get(key, sample[key]) != sample[key] for key in ("source", "symbol", "close_ms")):
            raise ValueError()
        flow = rows["FLOW"]
        check_confirmed_prints(data.get("frame"), rows)
        analysis_hunter_returns.check_saved(data.get("frame"), rows["HUNTER"])
        if "paired" in rows["QUANT"]["input_ids"] or "paired" in data.get("frame", {}).get("inputs", {}):
            from agents.analysis_correlations import check
            check(data.get("frame"), rows)
        if ("frame" in data or "oi_change" in flow["input_ids"]
                or {"cpi", "empsit", "fx", "ecb_policy", "broad_dollar"}.intersection(rows["NOVA"]["input_ids"])):
            frame = data["frame"]
            if (frame["id"] != sample["frame_id"]
                    or frame["id"] != identity({k:v for k,v in frame.items() if k != "id"})):
                raise ValueError()
            nova_keys = frame["inputs"].keys() | rows["NOVA"]["input_ids"].keys()
            if nova_keys & {"macro", "treasury", "cpi", "empsit", "fx", "ecb_policy", "broad_dollar"}:
                from agents.analysis_rates import check_saved
                check_saved(frame, rows["NOVA"])
            if ("oi_change" in frame["inputs"]) != ("oi_change" in flow["input_ids"]):
                raise ValueError()
            for key in ("perp", "depth", "oi_change"):
                if key in flow["input_ids"] and flow["input_ids"][key] != identity(frame["inputs"][key]):
                    raise ValueError()
            if "oi_change" in flow["metrics"]:
                from agents.analysis_perp import comparison, valid, valid_previous
                previous, current = frame["inputs"]["oi_change"], frame["inputs"]["perp"]
                if not (valid_previous(previous, flow["close_ms"])
                        and valid(current, flow["close_ms"], flow["asof_ms"])):
                    raise ValueError()
                metrics, fact = comparison(previous, current)
                if (identity(metrics) != identity(flow["metrics"]["oi_change"])
                        or not flow["evidence"][-1].endswith(" " + fact)):
                    raise ValueError()
        if review is not None and (
                review["frame_id"] != sample["frame_id"] or review["orders_enabled"] is not False
                or review["paper_only"] is not True or review["used_for_book"] is not False
                or review["entry_blocked"] is not True or type(review["reason"]) is not str
                or review["decision"] not in ("WAIT", "MORE_ANALYSIS", "INSUFFICIENT", "RISK_LIMIT", "HALTED")):
            raise ValueError()
        return rows
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None


def _bounded(parts, reference):
    suffix = " 의견 ID " + reference
    text = " ".join(dict.fromkeys(parts)).replace("<", "＜").replace(">", "＞")
    text = "".join(ch if ch.isprintable() else " " for ch in text)
    room = 4096 - len(suffix.encode()) - len("…".encode())
    if len(text) + len(suffix) > 1600 or len(text.encode()) + len(suffix.encode()) > 4096:
        text = text[:1599-len(suffix)].encode()[:room].decode(errors="ignore").rstrip() + "…"
    return text + suffix


def _metrics(row):
    # Nested objects include records for other periods. The analyst's written
    # evidence already covers them. Never stringify the frame or raw headlines.
    for key, value in sorted(row["metrics"].items()):
        if type(value) in (int, float):
            yield f"{key} {value:.10g}" if type(value) is float else f"{key} {value}"
        elif key == "basis" and value in ("ENTRY", "EXIT"):
            yield "비용 기준은 신규 모의 진입입니다." if value == "ENTRY" else "비용 기준은 보유분 청산입니다."


def _supplements(row):
    """FLOW appends facts and prepends counters in the order prints, depth, perp."""
    if not row["verifiable"]:
        return {}
    if row["agent"] == "WHALE" and "prints" in row["metrics"]:
        return {"prints": (row["evidence"][0], row["counter"][0])}
    present = [k for k in ("perp", "depth", "prints") if k in row["metrics"]]
    return {k: (row["evidence"][-1-i], row["counter"][i]) for i, k in enumerate(present)}


def _print_sample(row):
    citation = _supplements(row).get("prints")
    if citation:
        yield from citation
        yield row["uncertainty"]
    else:
        yield "직전 5분봉의 공개 체결 표본이 부족합니다. 다음 마감 후 자료 수신 상태를 확인하세요."


def _outside_print_scope(text):
    if not re.search(r"체결|테이커|고래|표본|taker|prints?|trades?", text):
        return False
    return _CANDLE.findall(text) not in ([], ["5분봉"]) or bool(_PRINT_WORDS.sub("", text))


def _flow_topics(request):
    if not request or request[0] != "FLOW":
        return []
    # The book label itself contains the separator between 매수 and 매도.
    text = request[1]
    labels = []
    if text.startswith(_DEPTH_LABEL):
        labels.append(_DEPTH_LABEL)
        text = text.removeprefix(_DEPTH_LABEL).removeprefix("·")
    return labels + (text.split("·") if text else [])


def _basis_change(previous, current):
    """Measure a change in signed basis points, without rounding either quote first."""
    from agents.analysis_perp import _kst

    def quote(tick):
        mark, index = Decimal(tick["mark_price"]), Decimal(tick["index_price"])
        return mark, index, 10_000 * (mark-index) / index

    def bp(value):
        return f'{Decimal(format(value, ".10g")).normalize():+f} bp'

    prior = previous["receipt"]
    m0, i0, before = quote(prior)
    m1, i1, after = quote(current)
    # Each price has at most 14 significant digits. Subtract exact cross
    # products first so similar ratios retain even a very small difference.
    delta = 10_000 * (m1*i0 - m0*i1) / (i0*i1)
    elapsed = current["provider_ms"] - prior["provider_ms"]
    boundary = " 두 관측 사이에 예정 정산 시각이 지났습니다." if prior["next_funding_ms"] != current["next_funding_ms"] else ""
    return ("Bybit BTCUSDT 무기한 · 표시가격과 지수가격의 괴리율. "
            f"직전 분석 #{previous['previous_seq']} · {_kst(prior['provider_ms'])} · "
            f"표시가격 {m0:f} USDT · 지수가격 {i0:f} USDT · {bp(before)}. "
            f"이번 관측 · {_kst(current['provider_ms'])} · 표시가격 {m1:f} USDT · 지수가격 {i1:f} USDT · {bp(after)}. "
            f"실제 관측 간격 {elapsed // 1000}.{elapsed % 1000:03d}초 · 괴리율 증감 {bp(delta)}.{boundary} "
            "각 시점의 괴리율은 (표시가격 − 지수가격) ÷ 지수가격 × 10,000입니다. 두 관측 사이의 경로는 확인할 수 없습니다.")


def _ticker_change(data, row, text, *, basis=False):
    """Read two validated quotes already paired by this round's OI analysis."""
    from agents.analysis_audit_score import _round
    from agents.analysis_peer_frame import reproduces_flow
    from agents.analysis_perp import _kst
    from agents.analysis_team import _ms

    if basis and not _BASIS_CHANGE.fullmatch(text):
        return ("요청한 조건의 괴리율 비교를 보류합니다. "
                "‘직전 관측 대비 괴리율 변화’처럼 Bybit BTCUSDT 무기한의 한 항목만 질문하세요.")
    if not basis and not _FUNDING_CHANGE.fullmatch(text):
        return ("같은 계약의 정산 전 펀딩비율 두 건만 비교합니다. "
                "‘직전 관측 대비 펀딩비율 변화’처럼 한 항목만 질문하세요.")
    if row["status"] == "ERROR":
        label = "괴리율" if basis else "펀딩비율"
        return f"이 회차의 FLOW 분석 오류로 {label} 비교를 보류합니다. 새 분석을 요청하세요."
    if ("oi_change" not in row["metrics"] or row["market_status"] != "CURRENT"
            or row["source"] != "BYBIT" or row["symbol"] != "BTCUSDT"):
        return ("이 회차에 비교할 Bybit BTCUSDT 무기한 관측분 두 건이 없습니다. "
                "연속된 두 마감에서 시세 수신을 확인하고 다시 분석하세요.")
    # _opinions has revalidated the two receipts and their cutoffs. The
    # follow-up must additionally reproduce the selected round's FLOW vote.
    try:
        original = {"source": row["source"], "close_ms": row["close_ms"], **data}
        asof = _ms(data["asof"]) if "asof" in data else row["asof_ms"]
        _round(original, asof, "CURRENT")
        frozen = data["frame"]
        if not row["verifiable"] or not reproduces_flow(frozen, row):
            raise ValueError()
        previous, current = frozen["inputs"]["oi_change"], frozen["inputs"]["perp"]
        prior = previous["receipt"]
    except (LookupError, TypeError, ValueError, ArithmeticError, OSError, AttributeError):
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None
    if basis:
        return _basis_change(previous, current)
    if prior["next_funding_ms"] != current["next_funding_ms"]:
        return "두 관측의 정산 예정 시각이 달라 비교를 보류합니다. 같은 정산 구간의 다음 관측 후 다시 분석하세요."
    before, after = (100 * Decimal(q["funding_rate"]) for q in (prior, current))
    elapsed = current["provider_ms"] - prior["provider_ms"]
    return (f"Bybit BTCUSDT 무기한 · 정산 예정 {_kst(current['next_funding_ms'])}. "
            f"직전 분석 #{previous['previous_seq']} · {_kst(prior['provider_ms'])} {before.normalize():+f}%, "
            f"이번 관측 · {_kst(current['provider_ms'])} {after.normalize():+f}%. "
            f"실제 관측 간격 {elapsed // 1000}.{elapsed % 1000:03d}초 · "
            f"펀딩비율 증감 {(after-before).normalize():+f}%p. "
            "정산 전 공개 비율입니다. 확정 펀딩비나 개인 정산액은 확인할 수 없습니다.")


def _question_scope(agent, text):
    """Keep the same read-only boundaries even when calculation failed."""
    def has(*words):
        return any(word in text for word in words)

    if agent.name == "NOVA" and "한계대출금리" in text:
        # Keep the route's full-match exception even if the analyst timed out.
        from agents.analysis_policy_evidence import lending_question
        if lending_question(text):
            return
    if has("중지", "중단", "정지", "멈춰", "멈추", "risk_stop"):
        yield "질문으로 정지 상태를 바꾸지 않았습니다. 신규 모의 진입을 중지하려면 SHIELD의 ‘긴급 정지’를 사용하세요."
    elif has("주문해", "매수해", "매도해", "송금", "출금", "실거래", "재개해", "해제해"):
        yield "질문으로 주문을 실행하거나 계좌와 위험 설정을 변경할 수 없습니다."
    if has("역할", "업무", "담당"):
        yield agent.role.assignment


def _fed_question(text):
    return any(k in text for k in ("금리", "연방기금", "뉴욕연은", "effr", "sofr"))


def _news_day(data, row, text):
    """Bound a PULSE query to the selected round's KST day, never the viewer's clock."""
    from agents.analysis_team_context import _coverage, news_asset

    dates = re.findall(r"오늘|어제", text)
    asset = news_asset(text)
    if not re.search(r"뉴스|기사|rss", text) or (not dates and not asset):
        return None
    if len(dates) > 1 or re.search(r"그제|그저께|내일|지난|이번주|이번달|최근|일주일|\d+(?:시|분|일|월|년)|utc|뉴욕", text):
        return "회의 당시 한국 시각으로 오늘 또는 어제 중 하루만 지정해 주세요."
    if asset == "UNSUPPORTED":
        return ("요청한 종목이나 조건으로는 뉴스 집계를 확인할 수 없습니다. "
                "BTC, ETH, SOL 중 한 종목씩 ‘오늘 ETH 뉴스 몇 건이야?’처럼 질문하세요.")
    limit = "제목 집계만으로 중요도 순위, 사건의 진위나 가격 영향을 판단할 수 없습니다."
    frame = data.get("frame")
    if not frame or row["market_status"] != "CURRENT" or row["source"] != "BYBIT":
        return "이 회차에는 시점을 확인할 수 있는 RSS 표본이 없습니다. " + limit

    from agents.analysis_peer_frame import calculate
    from agents.analysis_research_news import valid

    # Recheck both the frozen input IDs and this analyst's actual statement.
    # Never infer a fresh poll from a cached article list or a legacy summary.
    agent = ResearchAgent("PULSE")
    obs = agent.observe(frame)
    if agent.analyze(obs, calculate)["opinion_id"] != row["opinion_id"]:
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    if not valid(obs):
        return "이 회차에 검증된 RSS 수신 기록이 없어 날짜별 집계를 보류합니다. " + limit
    now = datetime.fromtimestamp(obs["asof_ms"] / 1000, timezone(timedelta(hours=9)))
    day = now - timedelta(days=1) if dates == ["어제"] else now if dates else None
    parts = []
    if day:
        parts.append(f"회의 기준 한국 시각 · {day:%Y-%m-%d} {dates[0]}.")
    if day is None:
        parts.append(f"회의 기준 한국 시각 · {now:%Y-%m-%d %H:%M:%S}까지 최근 24시간 표본입니다.")
    elif dates[0] == "어제":
        parts.append(f"최근 24시간 중 어제 {day:%H:%M:%S}부터 자정 전까지만 포함합니다.")
    else:
        parts.append(f"자정부터 회의 시각 {now:%H:%M:%S}까지의 표본입니다.")
    rss = obs["inputs"]["rss"]
    if not row["verifiable"]:
        # EMPTY, delayed and unavailable receipts have no usable headlines.
        # Their earlier per-source state is not a current collection result.
        return " ".join([*parts, *row["missing"], "날짜별 집계를 보류합니다.", limit])
    news = _coverage(obs, published_on=day, asset=asset)
    if asset:
        parts.append(f"{asset} 영문 제목 언급만 집계합니다.")
        if asset == "SOL":
            parts.append("Solana 표기만 인정하며 SOL 단독 표기는 제외합니다.")
    if news:
        n = news["counts"]
        mentions = f'{asset} 언급 {news["groups"]}건' if asset else f'BTC 언급 {n["btc"]}건'
        parts.extend([f'게시일 표기 기준 기사 {news["total"]}건 · 중복 후보를 묶은 {news["groups"]}건.',
                      f'{mentions} · 보안 {n["security"]}건 · 규제 {n["REGULATION"]}건 · ETF {n["ETF"]}건.',
                      ("분류는 겹칠 수 있습니다. 해당 표본의 출처 · " if asset else
                       "분류는 겹칠 수 있습니다. 해당 날짜의 출처 · ") + ", ".join(news["sources"]) + "."])
    elif asset:
        parts.append(f"수신 표본의 해당 기간에서 {asset} 언급 0건입니다.")
    else:
        parts.append("게시일 표기 기준 기사 0건입니다. 수신 표본에 해당 날짜의 기사가 없습니다.")
    labels = {"OK": "정상", "PARTIAL": "일부 수신", "EMPTY": "기사 없음",
              "INVALID": "검증 실패", "STALE": "기간 초과", "UNAVAILABLE": "수신 실패"}
    checked = datetime.fromtimestamp(rss["checked_ms"] / 1000, now.tzinfo)
    states = ", ".join(f"{name} {labels[state]}" for name, state in sorted(rss["sources"].items()))
    parts.extend([f"RSS 확인 {checked:%Y-%m-%d %H:%M:%S} KST · {states}.",
                  "회의에 저장된 제목 발췌분만 집계했습니다. 전체 보도량과 실제 발행 시각은 미확인입니다.", limit])
    return " ".join(parts)


def _ask(data, agent, row, text, review, request):
    """Match topics only. No question, article or generated text becomes a command."""
    def has(*words):
        return any(word in text for word in words)

    name = agent.name
    yield from _question_scope(agent, text)
    wanted = analysis_hunter_returns.requested_peers(text)
    if request and request[0] == "QUANT":
        if name == "QUANT":
            yield from _correlations(row, text, wanted)
        else:
            yield "같은 회차의 BTC 수익률 상관계수는 연구팀 QUANT에게 질문하세요."
        return
    if name == "HUNTER" and (wanted or has("다른종목", "상대강도", "후보", "순위", "비교")):
        peers = row["metrics"].get("universe", []) if row["verifiable"] else []
        if peers:
            yield "Bybit 5분봉 기준입니다."
            for item in peers:
                change = f'{item["symbol"]} 5봉 {item["change5_pct"]:+.4f}%'
                if item["symbol"] != "BTCUSDT":
                    relative = item["relative_pct"]
                    # Preserve the sign of a small lead without changing archived replies.
                    tiny = "hunter_ranking" in data["frame"] and 0 < abs(relative) < 0.00005
                    change += f" · BTC 대비 {relative:{'+.4g' if tiny else '+.4f'}}%p"
                yield change + f' · {item["rank"]}위 · {item["reason"]}'
        else:
            yield "이 회차에는 BTCUSDT와 같은 시각에 검증된 비교 자료는 없습니다."
        for symbol in wanted:
            if not any(item["symbol"] == symbol for item in peers):
                yield f"{symbol}은 이 회차의 순위에서 제외했습니다. 비교 자료 수신 후 새 회의를 시작하세요."
    elif wanted or has("다른종목"):
        yield "제 분석 대상은 BTCUSDT입니다. 같은 회차의 종목 간 비교는 HUNTER에게 문의하세요."
    available = _supplements(row) if name == "FLOW" else {}
    # A generic request for evidence must not fall through to the BTC
    # summary when it names a different ticker. OKX is allowed only as
    # the existing peer comparison, never as a substitute BTC ticker.
    if ("perp" in available or "prints" in row["metrics"]) and not request:
        words = _PRINT_WORDS if "prints" in row["metrics"] else _FLOW_WORDS
        other = words.sub("", text.replace("okx", "") if name == "FLOW" else text)
        if re.search(r"[a-z]", other) or has("바이낸스", "업비트", "빗썸", "코인베이스", "이더리움", "솔라나", "현물"):
            yield "이 시장을 확인할 자료가 없어 BTCUSDT 수치를 인용하지 않습니다."
            return
    topics = _flow_topics(request) if name == "FLOW" else []
    spread = has("스프레드", "spread") and not has("종가차이", "거래소간")
    book = "depth" in available and (spread or _DEPTH_LABEL in topics)
    perp = "perp" in available and any(t in _PERP_LABELS for t in topics)
    if perp and has("정산된", "확정", "지불", "지급", "차감", "받았", "내계좌", "내포지션", "내펀딩", "청구"):
        yield "정산 전 공개 펀딩비율만 저장합니다. 실제 정산 내역과 개인 지급액은 확인할 수 없습니다."
        return
    scope, allowed = text, _FLOW_WORDS
    if perp:
        change = row["metrics"].get("oi_change")
        if not change and has("증감", "증가", "감소", "늘었", "줄었", "변화", "변동", "추이"):
            yield "펀딩비율과 미결제약정이 한 시점에만 있어 증감을 계산할 수 없습니다. 같은 계약의 다른 시각 자료가 필요합니다."
            return
        if change and (_CHANGE.search(text) or topics == [_PERP_LABELS[1]]):
            if _PERP_LABELS[2] in topics:
                yield "표시가격과 지수가격의 두 시점 간 증감은 확인할 수 없습니다."
                return
            # Adjacent five-minute candles do not guarantee snapshots
            # exactly five minutes apart. Always cite the actual interval.
            scope = re.sub(r"(?<!\d)5분봉", "", text)
            if change["elapsed_ms"] == INTERVAL_MS:
                scope = re.sub(r"(?<!\d)5분전?", "", scope)
            if re.search(r"\d+(?:분|시간|일|주|개월|초)", scope):
                yield "요청한 기간의 증감을 확인할 수 없습니다. 직전 관측과 이번 관측의 미결제약정만 비교할 수 있습니다."
                return
            allowed = _COMPARISON_WORDS
    if book or perp:
        if allowed.sub("", scope):
            example = "‘Bybit BTCUSDT 호가·펀딩비·미결제약정’을" if perp else "‘Bybit BTCUSDT 호가’를"
            yield f"요청한 시장이나 조건을 확인할 자료가 없어 수치를 제시하지 않습니다. {example} 물어보세요."
            return
        if book:
            yield from available["depth"]
            topics = [t for t in topics if t != _DEPTH_LABEL]
        if perp:
            yield from available["perp"]
            topics = [t for t in topics if t not in _PERP_LABELS]
        if has("체결", "테이커", "표본"):
            yield from _print_sample(row)
        if not topics:
            return
    if request and name == request[0]:
        remaining = "·".join(topics) if name == "FLOW" else request[1]
        if name == "NOVA" and "국채 수익률" in remaining and "treasury" in row["metrics"]:
            from agents.analysis_yield_curve import explain
            yield from explain(row, text)
            remaining = "·".join(k for k in remaining.split("·") if k != "국채 수익률")
            if not remaining:
                return
        yield f"이 회차에는 {remaining} 자료가 없어 수치와 방향을 판단할 수 없습니다."
        if name == "FLOW":
            yield "거래소 간 종가 차이와 체결 표본으로 대신 계산할 수 없습니다. 같은 시각의 거래소 원자료가 필요합니다."
        elif name == "NOVA":
            yield "기사 제목이나 뉴욕 연은 단기 금리로 추정하지 않습니다. 해당 기관의 공식 발표 자료와 발표 시각이 필요합니다."
        else:
            yield "거래소의 공개 체결에는 지갑 정보가 없습니다. 시각과 출처를 검증한 온체인 기록이 필요합니다."
        return
    if name == "NOVA" and _fed_question(text):
        if row["verifiable"] and "spread_bps" in row["metrics"]:
            yield from row["evidence"][:4]
            yield from row["counter"][:2]
        elif data.get("frame", {}).get("inputs", {}).get("macro", {}).get("status") == "DATE_MISMATCH":
            if {"treasury", "cpi", "empsit", "fx", "ecb_policy", "broad_dollar"}.intersection(row["metrics"]):
                yield "EFFR와 SOFR의 적용일이 달라 차이를 계산하지 않았습니다."
            yield "두 금리의 실제 발표 시각은 확인되지 않았습니다."
        else:
            yield "이 회차에는 같은 적용일의 뉴욕 연은 금리 두 건을 확인할 수 없습니다."
        # In ECB-enabled rounds, "금리 근거" must not append the entire
        # set of macro observations after the specific NY Fed response.
        if {"fx", "ecb_policy", "broad_dollar"}.intersection(row["input_ids"]):
            return
    peer_only = name == "FLOW" and has("okx", "거래소간", "종가차이")
    if (name in ("WHALE", "FLOW") and has("체결", "테이커", "고래", "온체인", "표본")
            or name == "FLOW" and has("수급") and not peer_only and "prints" in row["metrics"]):
        yield from _print_sample(row)
    if name == "FLOW" and has("okx", "거래소", "종가차이", "스프레드", "수급"):
        if row["verifiable"] and "peer" in row["metrics"]:
            # The ticker, book and prints are Bybit-only. None is an OKX sample.
            n = len(available)
            yield from (row["evidence"][:-n] if n else row["evidence"])
            yield from row["counter"][n:]
        else:
            yield "같은 시각의 OKX 거래량과 종가를 검증한 기록이 없습니다."
        if peer_only:
            return
    if has("어제", "이번달", "지난달", "이번주", "지난주"):
        yield "요청한 기간 전체의 집계는 없습니다. 저장된 회차 기준으로 답합니다."
    if has("거부", "정지", "위험", "결론", "투표", "결정", "검토결과", "보류", "관망", "차단") and name in (
            "ATLAS", "SHIELD", "EXECUTOR", "SECRETARY"):
        if review is None:
            yield "이 회차의 최종 검토 기록은 아직 없습니다."
        else:
            if has("거부") and review.get("shield_veto") is False:
                yield "해당 회차에서 SHIELD는 거부권을 행사하지 않았습니다."
            yield "해당 회차의 검토 사유 · " + review["reason"]
    if not row["verifiable"]:
        return
    if name in ("AUDITOR", "EXECUTOR", "SHIELD") and has(
            "개인", "손실", "손익", "성과", "잔고", "비용", "거부", "보유", "위험", "리스크", "이유", "왜"):
        yield "입력 원장은 독립 관측용입니다. 개인 모의 청산 기록은 MEMORY에서 확인하세요."
        if "POSITION_OPEN" in row["metrics"].get("reasons", []):
            yield f'관측 원장에 {row["metrics"]["held"]:.8g} BTC를 보유해 추가 매수를 거부했습니다.'
    evidence = row["evidence"]
    if name == "MEMORY":
        personal = has("개인", "손실", "손익", "청산", "비용", "수수료", "슬리피지")
        last = row["metrics"].get("audit_last")
        if has("맞았", "맞아", "적중", "틀렸", "사후평가", "예측결과") or (
                not personal and has("평가", "회의결과", "성과")):
            if last:
                # MEMORY cites the latest assessment after any personal ledger entries.
                yield evidence[-1]
                side, move = last["decision"], last["change_pct"]
                if side in ("LONG", "SHORT"):
                    hit = move > 0 if side == "LONG" else move < 0
                    yield ("해당 구간의 가격 방향과 일치했습니다." if hit else
                           "해당 구간의 가격 방향과 일치하지 않았습니다.")
                else:
                    yield "한 방향으로 결론 내린 기록이 없어 회의의 적중 여부를 판정하지 않습니다."
                yield from row["counter"]
            else:
                yield "이 회차 이전에 검증된 사후 평가가 없어 방향 적중 여부를 판단할 수 없습니다."
        elif personal and last:
            evidence = evidence[:-1]  # Forward price movement cannot explain ledger costs.
        if personal and not row["metrics"].get("paper_outcomes"):
            yield "연결된 개인 모의 청산 결과가 없어 해당 회의의 성과를 판단할 수 없습니다."
    if name in ("QUANT", "STRATEGY", "HUNTER") and has("성과", "순위", "최고", "가장", "비교", "우열"):
        yield from row["counter"]
        yield row["uncertainty"]
    if name in ("PULSE", "NOVA") and has("뉴스", "기사", "중요", "발표"):
        yield row["uncertainty"]
        if has("중요", "순위"):
            yield "제목 집계만으로 중요도 순위를 정할 수 없습니다."
    if has("수정", "바뀌", "변경", "이전"):
        for change in data.get("revisions", []):
            if change["agent"] == name:
                if (change["current"] != row["opinion_id"] or change["new"] != agent.vote(row)
                        or change["old"] not in ("LONG", "SHORT", "WAIT")):
                    raise ValueError("RESEARCH_REPLAY_MISMATCH")
                yield f"이전 판단 {change['old']} → 이번 판단 {change['new']}"
                yield from row["evidence"]
    for words, key in (
        (("왜", "근거", "이유", "판단", "과거", "유사", "사례", "비교", "거부", "위험", "리스크",
          "손실", "손익", "비용", "성과", "뉴스", "기사", "브리핑", "보고", "업무"), "evidence"),
        (("반대", "반박", "반례", "약점"), "counter"),
        (("시나리오", "대안", "가정"), "scenarios"),
        (("무효", "변경", "조건", "바뀌", "재검토"), "invalid_if"),
    ):
        if has(*words):
            yield from (evidence if key == "evidence" else row[key])
    if has("위험", "위기", "리스크", "거부", "불확실", "누락", "부족", "한계", "유사", "과거"):
        yield row["uncertainty"]
    if has("계산", "지표", "수치", "값", "데이터", "rsi", "macd", "atr", "adx", "vwap", "수수료", "슬리피지"):
        yield from _metrics(row)


def _context(row, parent):
    # Carry the prior task and its recorded outcome, never its free-form text.
    # A follow-up is about the same original evidence even after a revision.
    task = parent["task"]
    match = next(r for r in parent["replies"] if r["agent"] == row["agent"])
    if match["reference"] != row["opinion_id"]:
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    if task == "VERIFY":
        yield {
            "MATCH": "앞선 재계산은 원본과 일치했습니다. 수익성은 별도 검증이 필요합니다.",
            "MISMATCH": "앞선 재계산이 원본과 다릅니다. 저장된 의견을 수정하지 않고 원인을 확인해야 합니다.",
            "UNAVAILABLE": "앞선 요청에서는 근거를 재검증할 수 없었습니다.",
        }[match["verification"]]
    elif task == "COUNTER" and row["verifiable"]:
        yield from row["counter"]
    elif task == "GAPS" and row["status"] != "ERROR":
        yield row["uncertainty"]
    elif task == "CONDITIONS" and row["verifiable"]:
        yield from row["invalid_if"]


_FAILURES = {"TIMEOUT": "분석 시간 초과", "WORKER_START": "분석 시작 실패", "ANALYSIS_FAILED": "계산 실패"}


def _prior_veto(data, history):
    """Explain the execution guard as of publication, separate from this vote."""
    from agents.analysis_paper_session import slot_veto

    seq, events = history.round_seq, history.events
    if (type(seq) is not int or not 0 < seq <= len(events) or events[seq-1]["seq"] != seq
            or events[seq-1]["kind"] not in ("RESEARCH", "REVISE") or events[seq-1]["data"] is not data):
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    detail = slot_veto(events[:seq-1], data["close_ms"], events[seq-1]["created_ms"])
    if detail:
        return ("이 회차보다 앞선 " + _slot_reason(detail) +
                " 같은 봉의 신규 모의 진입은 차단됩니다. 다음 확정봉에서 위험을 다시 검토하세요."
                " 기존 정지와 한도는 유지됩니다.")
    return None


def _observer_recovery(row):
    """Describe only the selected control's recorded input gap, never today's feed."""
    if row["verifiable"] or row["agent"] not in ("SHIELD", "EXECUTOR", "AUDITOR"):
        return None
    missing, ids = row["missing"], row["input_ids"]
    # An unavailable worker can carry arbitrary error labels. Only the control
    # calculation emits matching reason codes and records which inputs arrived.
    if row["metrics"].get("reasons") not in (missing, ["ADMIN_STOP", *missing]):
        return None
    if row["status"] == "ERROR":
        if missing == ["INVALID_LEDGER"] and "ledger" in ids:
            reason = "이 회차의 잔고와 손익을 검증하지 못했습니다."
        elif missing == ["INVALID_RISK"] and "risk" in ids:
            reason = "이 회차의 위험 한도 검증에 실패했습니다."
        else:
            return None
    elif row["status"] == "INSUFFICIENT" and (
            ("MISSING_LEDGER" in missing and "ledger" not in ids)
            or ("MISSING_RISK" in missing and "risk" not in ids and row["agent"] != "AUDITOR")):
        if row["source"] == "CSV":
            reason = "이 회차는 과거 CSV 분석으로 현재 관측 자료를 사용하지 않습니다."
        elif row["market_status"] == "DELAYED":
            reason = "이 회차에는 BTC 시세가 지연되어 관측 자료를 사용하지 않았습니다."
        else:
            # Delay, a chart mismatch and an absent observer all leave the
            # same frozen opinion. Do not attribute it to a particular outage.
            subject = "원장과 위험 한도" if "MISSING_RISK" in missing else "원장"
            reason = (f"이 회차에 필요한 {subject} 자료를 확인하지 못했습니다. "
                      "저장된 기록만으로는 원인을 구분할 수 없습니다.")
    else:
        return None
    if row["source"] == "BYBIT" and row["agent"] in ("SHIELD", "EXECUTOR"):
        reason += " 같은 봉에서는 신규 모의 진입이 차단됩니다. 다음 확정봉을 기다리세요."
    return (reason + " 공개 관측 원장과 개인 모의 원장은 별개입니다. "
            "Bybit BTCUSDT 차트와 공개 관측 원장이 같은 마감 기준으로 검증된 뒤 새 회의에서 다시 확인하세요. "
            "질문으로 기존 판단이나 위험 설정이 바뀌지 않습니다.")


def _failure(row, task, review):
    # A worker error says nothing about source availability. Never quote raw
    # exceptions or infer a market observation from the presence of inputs.
    missing = row["missing"]
    reason = _FAILURES.get(missing[0], "분석 오류") if len(missing) == 1 else "분석 오류"
    recovery = _observer_recovery(row) if task != "COUNTER" else None
    yield f"{reason}로 이 회차의 판단을 보류했습니다."
    if task == "COUNTER":
        yield "검증된 반대 근거가 없습니다."
    elif task == "CONDITIONS":
        yield "판단 변경 조건을 확인할 수 없습니다."
    elif task == "VERIFY":
        yield "비교할 원본 계산 결과가 없어 검산할 수 없습니다."
    elif not recovery:
        yield "자료가 부족한지는 이 오류만으로 알 수 없습니다."
    if recovery:
        yield recovery
    yield "검산해도 최초 의견과 투표는 바뀌지 않습니다."
    if row["source"] == "BYBIT" and row["agent"] in ("SHIELD", "EXECUTOR"):
        if review is None:
            yield "이 회차의 최종 검토 기록은 아직 없습니다."
        else:
            yield "이 회차의 최종 검토 결과 · " + _VERDICTS[review["decision"]]
        yield "같은 봉의 신규 모의 진입은 차단됩니다. 다음 확정봉에서 위험을 다시 검토하세요. 기존 정지와 한도는 유지됩니다."
    elif not recovery:
        yield "새 회의에서 다시 분석하세요."


_CASE_COMPARISON = re.compile(
    r"(?:(?:이번|해당)회차(?:의)?)?(?:btcusdt|btc|비트코인)?"
    r"(?P<cases>(?:과거)?유사(?:구간|사례)|같은이동평균배열|(?:상단)?돌파(?:와|·|과|및)(?:하단이탈후)?복귀)"
    r"(?:의|에서)?(?:6봉(?:의)?(?:수익률|변화율)?(?:을|를)?)?"
    r"(?:기본비용(?:과|대비|·))?(?:왕복)?비용(?:2배|두배)?(?:을|를|으로|로|적용후)?"
    r"(?:비교|알려|보여)(?:해)?(?:줘|주세요)?[.?!？]*"
)


def _case_comparison(data, row, text):
    name = row["agent"]
    if name not in ("QUANT", "STRATEGY") or "비용" not in text:
        return None
    # The saved hypotheses only support BTC, one skipped bar and six held
    # bars. Never substitute them for a custom fee, period, venue or asset.
    prompt = re.sub(rf"^{name.lower()}(?:에게|한테)?", "", text)
    match = _CASE_COMPARISON.fullmatch(prompt)
    if match:
        target = "STRATEGY" if "돌파" in match["cases"] else "QUANT"
        if name != target:
            return f"이 사례의 비용 비교는 연구팀 {target}에게 질문하세요."
        from agents.analysis_case_costs import answer as compare
        return compare(data, row)
    if re.search(r"유사(?:구간|사례)|같은이동평균배열|돌파.*복귀", text):
        return ("요청한 범위의 비용 비교를 보류합니다. 선택한 BTC 회차의 6봉 사례에 한해 "
                "기본 비용과 두 배 비용을 비교할 수 있습니다.")
    return None


def _reply(data, row, task, text, review, parent, request, history, question):
    name = row["agent"]
    extra = {"trades", "trade_gap", "depth", "perp", "rss", "paired", "treasury", "cpi", "empsit", "fx", "ecb_policy", "broad_dollar", "onchain"}
    agent = ResearchAgent(name) if row["input_ids"].keys() & extra else Agent(name)
    explanation = agent.explain(row)
    parts = [f"{name} 규칙 기반 답변 ·"]
    if (history is not None and task in ("ASK", "CONDITIONS") and name in ("SHIELD", "EXECUTOR")
            and row["source"] == "BYBIT" and row["market_status"] == "CURRENT"):
        if prior := _prior_veto(data, history):
            parts.append(prior)
    if (task == "ASK" and name == "MEMORY" and request is None and periods.scoped(text)
            and not meeting_query(text) and not seven_query(text)):
        # Exact period questions were handled before per-role replies. A
        # generic summary here can quote an unrelated latest order or P&L.
        parts.extend(_question_scope(agent, text))
        parts.append("요청한 기간의 손익을 확인할 수 없습니다. 오늘, 어제, 이번 주, 지난주, 이번 달, 지난달 중 "
                     "한 기간을 골라 ‘지난달 개인 모의 손익’처럼 질문하세요.")
        return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                    answer=_bounded(parts, row["opinion_id"]))
    if task == "ASK" and name == "MEMORY" and entries.query(text):
        entry = row["metrics"].get("entry_last")
        if row["status"] == "ERROR":
            parts.append("저장된 주문 근거를 검증하지 못했습니다. 모의 주문 회고에서 원장을 다시 확인하세요.")
        elif entry is None:
            parts.append("이 회의가 참조한 기록에서 확인 가능한 개인 모의 매수 주문이 없습니다. "
                         "전체 이력은 모의 주문 회고에서 확인하세요.")
        else:
            records = data.get("frame", {}).get("inputs", {}).get("memory", [])
            if (not row["verifiable"] or row["input_ids"].get("memory") != identity(records)
                    or not entries.matches(records, row)
                    or entries.describe(entry) not in row["evidence"]):
                raise ValueError("RESEARCH_REPLAY_MISMATCH")
            parts.extend(("이 회의가 참조한 기록 중 기준 봉 마감 전 마지막 매수입니다.", entries.describe(entry),
                          "미체결분에는 손익을 매기지 않습니다. 이후 상태는 모의 주문 회고에서 확인하세요."))
        return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                    answer=_bounded(parts, row["opinion_id"]))
    if task == "ASK" and personal_fill(text):
        parts.append("개인 모의 주문과 체결 여부는 연구 탭의 개인 모의 원장에서 확인하세요. "
                     "공개 시장 체결로 개인 주문 상태를 판단하지 않습니다.")
        return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                    answer=_bounded(parts, row["opinion_id"]))
    if task in ("ASK", "VERIFY"):
        comparison = _case_comparison(data, row, text)
        if comparison:
            parts.extend(_question_scope(agent, text))
            if task == "VERIFY":
                parts.append("검산 대상은 선택한 회차의 원본 의견입니다.")
            parts.append(comparison)
            return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                        answer=_bounded(parts, row["opinion_id"]))
    if (task in ("ASK", "VERIFY") and name == "HUNTER" and row["status"] != "ERROR"
            and not correlation_question(text)):
        message = analysis_hunter_returns.compare(data, row, text, _CANDLE.findall(text))
        if message:
            parts.extend(_question_scope(agent, text))
            if task == "VERIFY":
                parts.append("검산 대상은 원래 후보 선정 의견입니다.")
            parts.append(message)
            return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                        answer=_bounded(parts, row["opinion_id"]))
    if task in ("ASK", "VERIFY") and name == "FLOW":
        message = analysis_flow_depth.compare(data, history, text)
        if message:
            parts.extend(_question_scope(agent, text))
            if task == "VERIFY":
                parts.append("검산 대상은 선택한 회차의 FLOW 원본 의견입니다.")
            parts.append(message)
            return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                        answer=_bounded(parts, row["opinion_id"]))
    if task in ("ASK", "VERIFY") and name == "WHALE" and row["status"] != "ERROR":
        from agents.analysis_chain_comparison import compare
        from agents.analysis_chain_evidence import explain
        message = compare(data, history, text)
        if message and task == "VERIFY":
            parts.append("검산 대상은 선택한 회차의 WHALE 원본 의견입니다.")
        if not message:
            message = explain(row, text)
        if message:
            parts.extend(_question_scope(agent, text))
            parts.append(message)
            return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                        answer=_bounded(parts, row["opinion_id"]))
    # Dialogue.prepare independently rechecks the complete saved opinion.
    # Restrict just the displayed explanation to the series the owner named.
    if task == "VERIFY" and name == "NOVA" and row["status"] != "ERROR":
        scope = re.sub("다시계산|재계산|검산", "", text)
        requested = source_question(scope)
        if ((requested and requested[0] == "NOVA") or _fed_question(scope)
                or re.search(r"bls|노동통계국|인플레이션|미국물가|달러인덱스", scope)):
            task, text, request = "ASK", scope, requested
            parts.append("검산 대상은 저장된 NOVA 원본 의견입니다.")
    if (task in ("ASK", "VERIFY") and name == "NOVA" and row["status"] != "ERROR"
            and ("broad_dollar" in row["input_ids"] or "dtwexbgs" in text or "광의달러" in text)):
        from agents.analysis_dollar_evidence import explain
        message = explain(row, text)
        if message:
            parts.extend(_question_scope(agent, text))
            parts.append(message)
            return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                        answer=_bounded(parts, row["opinion_id"]))
    # Missing policy data in an older round still belongs to the policy
    # question. Neither the ECB FX feed nor NY Fed rates can stand in.
    if task in ("ASK", "VERIFY") and name == "NOVA" and row["status"] != "ERROR":
        from agents.analysis_policy_evidence import explain
        message = explain(row, text)
        if message:
            parts.extend(_question_scope(agent, text))
            parts.append(message)
            return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                        answer=_bounded(parts, row["opinion_id"]))
    # Older rounds can lack FX. A missing series still needs its own explanation.
    if (task in ("ASK", "VERIFY") and name == "NOVA" and row["status"] != "ERROR"
            and ("fx" in row["input_ids"] or task == "VERIFY" or not request)):
        from agents.analysis_fx_evidence import explain
        message = explain(row, text)
        if message:
            parts.extend(_question_scope(agent, text))
            parts.append(message)
            return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                        answer=_bounded(parts, row["opinion_id"]))
    # Older CPI/NFP questions keep their original missing-series replies.
    # New BLS aliases must not fall back to the generic Fed summary either.
    if (task in ("ASK", "VERIFY") and name == "NOVA" and row["status"] != "ERROR"
            and ({"cpi", "empsit"}.intersection(row["input_ids"])
                 or not request and re.search(r"bls|노동통계국|인플레이션|미국물가", text))):
        from agents.analysis_bls_questions import explain
        message = explain(row, text)
        if message:
            parts.extend(_question_scope(agent, text))
            parts.append(message)
            return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                        answer=_bounded(parts, row["opinion_id"]))
    if task == "ASK" and name == "PULSE" and row["status"] != "ERROR":
        message = _news_day(data, row, text)
        if message:
            parts.extend(_question_scope(agent, text))
            parts.append(message)
            return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                        answer=_bounded(parts, row["opinion_id"]))
    if task == "ASK" and name in ("WHALE", "FLOW"):
        if name == "FLOW":
            topics = _flow_topics(request)
            if _PERP_LABELS[0] in topics and (_CHANGE.search(text) or _RATE_COMPARISON.search(text)):
                message = _ticker_change(data, row, text)
            elif _PERP_LABELS[2] in topics and "괴리" in text and (
                    _CHANGE.search(text) or re.search(r"괴리율?(?:차이|비교)", text)):
                message = _ticker_change(data, row, text, basis=True)
            else:
                message = analysis_flow_depth.describe(data, row, question)
        else:
            message = (describe_share(data, row, text) if whale_share_question(text)
                       else whale_comparison.compare(data, history, text))
        # Guard the generic answer too, even without a funding ticker. Check
        # after the dedicated two-bar and size questions, before any summary.
        if message is None and row["status"] != "ERROR" and _outside_print_scope(text):
            message = ("요청한 시장이나 조건의 체결 자료를 확인할 수 없어 수치를 제시하지 않습니다. "
                       "‘Bybit BTCUSDT 무기한 직전 5분봉의 공개 체결 표본은?’처럼 질문하세요.")
        if message is not None:
            parts.extend(_question_scope(agent, text))
            parts.append(message)
            return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                        answer=_bounded(parts, row["opinion_id"]))
    if task == "ASK" and name == "MEMORY" and seven_query(text):
        parts.extend(_seven(data, row, text, history))
    elif (task == "ASK" and name == "MEMORY" and meeting_query(text)
          and (_specific_meeting(text) or row["metrics"].get("committee_last"))
          and not any(k in text for k in ("개인", "청산", "수수료", "슬리피지"))):
        # Keep a scoped lookup separate from the unqualified summary, which
        # can contain another committee's most recent price assessment.
        parts.extend(_committee(data, row, text, history))
    elif row["status"] == "ERROR":
        if task == "ASK":
            parts.extend(_question_scope(agent, text))
            if parent is not None:
                parts.extend(_context(row, parent))
    elif task in ("ASK", "VERIFY") and name == "CHART" and _chart_interval_request(text):
        parts.extend(_question_scope(agent, text))
        if task == "VERIFY":
            parts.append("검산 대상은 저장된 5분봉 원본 의견입니다.")
        parts.append(_chart_bucket(data, row, text))
    elif task in ("ASK", "VERIFY") and name == "CHART" and _outside_chart_market(row, text):
        parts.extend(_question_scope(agent, text))
        parts.append("요청한 종목이나 시장 조건을 확인할 수 없습니다. "
                     "이 회차의 BTCUSDT 기준으로 ‘비트코인 판단 근거는?’처럼 질문하세요.")
    elif task == "COUNTER":
        if row["verifiable"]:
            parts.extend(row["counter"])
        else:
            parts.append("확인 가능한 반대 근거가 없어 판단을 보류합니다.")
    elif task == "GAPS":
        if not explanation["missing"]:
            parts.append("기록된 누락 항목은 없습니다.")
        parts.append(explanation["uncertainty"])
    elif task == "CONDITIONS":
        if row["verifiable"]:
            proposal = agent.propose(row)
            parts.extend(proposal["invalid_if"])
            parts.extend(proposal["conditions"])
    elif task == "VERIFY":
        parts.extend(("저장된 원본 의견", explanation["summary"]))
        if row["verifiable"]:
            parts.extend(explanation["evidence"])
            parts.extend(_metrics(row))
    else:
        if not request or name != request[0]:
            if parent is not None:
                parts.extend(_context(row, parent))
            # A curve or a labor report must never stand in for a missing NY Fed pair.
            if not (name == "NOVA" and _fed_question(text) and {"treasury", "cpi", "empsit", "fx", "ecb_policy", "broad_dollar"}.intersection(row["metrics"])
                    and "spread_bps" not in row["metrics"]):
                parts.append(explanation["summary"])
        before = len(parts)
        parts.extend(_ask(data, agent, row, text, review, request))
        if len(parts) == before and row["verifiable"]:
            parts.extend(explanation["evidence"])
            parts.append("근거, 반대 의견, 위험, 조건과 지표를 질문할 수 있습니다.")
    if row["status"] == "ERROR":
        parts.extend(_failure(row, task, review))
    elif task != "COUNTER":
        if not row["verifiable"]:
            parts.append("확인 가능한 분석 근거가 없어 판단을 보류합니다.")
        if recovery := _observer_recovery(row):
            parts.append(recovery)
        elif explanation["missing"]:
            parts.append("추가 확인 필요 · " + ", ".join(explanation["missing"]))
    return dict(agent=name, status=row["status"], reference=row["opinion_id"],
                answer=_bounded(parts, row["opinion_id"]))


def replies(data, agent, task, question, *, review=None, parent=None, history=None):
    """One request produces one ordered set of independently cited answers."""
    if type(agent) is not str or (agent not in ROLES and agent not in CHANNELS) or task not in TASKS:
        raise ValueError("DESK_REQUEST_INVALID")
    if (type(question) is not str or not question.strip() or len(question) > 80
            or not question.isprintable() or "<" in question or ">" in question):
        raise ValueError("DESK_QUESTION_INVALID")
    # A space between digits cannot silently turn two identifiers into one.
    text = re.sub(r"(?<!\d) | (?!\d)", "", " ".join(question.casefold().split()))
    rows = _opinions(data, review)
    targets = [agent] if agent in ROLES else CHANNELS[agent]["members"]
    period = periods.requested_period(question) if task == "ASK" else None
    # A fee on BTC blocks is not an expense in the personal paper ledger.
    block_question = agent == "WHALE" and any(t in text for t in ("블록", "네트워크", "온체인", "mempool"))
    if task == "ASK" and not block_question and (period or _cycle_question(text)):
        if agent == "MEMORY" and rows[agent]["status"] == "ERROR":
            message = "이 회차에서 MEMORY 분석 오류가 발생해 개인 모의 원장 조회를 보류합니다. 다음 확정봉에서 다시 분석하세요."
        else:
            message = (periods.answer(period, agent, data, history) if period
                       else _cycle_answer(data, agent, question, history))
        return [dict(agent=name, status=rows[name]["status"], reference=rows[name]["opinion_id"],
                     answer=_bounded([f"{name} 규칙 기반 답변 ·", message], rows[name]["opinion_id"]))
                for name in targets]
    past = direction.query(question) if task == "ASK" else None
    if past is not None:
        # The answering role still cites its selected round. The explicitly
        # labelled historical review and its assessment are separate evidence.
        message = direction.respond(past, agent, data, history)
        return [dict(agent=name, status=rows[name]["status"], reference=rows[name]["opinion_id"],
                     answer=_bounded([f"{name} 규칙 기반 답변 ·", message], rows[name]["opinion_id"]))
                for name in targets]
    if task == "ASK" and any(word in text for word in ("반대의견만", "반대만", "반박만", "반례만")):
        task = "COUNTER"
    request = source_question(question) if task == "ASK" else None
    return [_reply(data, rows[name], task, text, review, parent, request, history, question) for name in targets]


def answer(data, name, question, *, review=None, history=None):
    """Preserve the single-specialist CONSULT payload."""
    if type(name) is not str or name not in ROLES:
        raise ValueError("DESK_QUESTION_INVALID")
    reply, = replies(data, name, "ASK", question, review=review, history=history)
    return dict(question=question, answer=reply["answer"], reference=reply["reference"])

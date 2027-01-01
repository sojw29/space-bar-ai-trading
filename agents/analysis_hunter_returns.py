"""Read-only HUNTER comparisons on the selected round's aligned closed bars."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
from math import isfinite
import re

from agents.analysis_peer_receipt import SYMBOLS, valid
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS as I


_COUNTS = {"5분봉": 1, "15분봉": 3, "1시간봉": 12}
_WORDS = re.compile(
    r"hunter|헌터|bybit|바이비트|무기한|(?:btc|eth|sol)(?:/?usdt)?|비트코인|이더리움|솔라나|"
    r"저장된|이번|회차|마지막|최근|직전|확정된?|닫힌|완료된?|마감|기준|시가|종가|대비|가격|수익률|변화율|변동률|등락률|"
    r"상대강도|비교|차이|각각|어떻게|어때|얼마야?|몇|퍼센트|확인|알려|보여|분석|설명|계산|검산|재계산|다시계산|해줘|주세요|"
    r"에게|한테|대해|그리고|에서|인가요|[의과와랑및은는이가을를도만좀줘해돼나요]|[?？!.,·/]"
)
_LEGACY = re.compile(r"5봉|후보|순위|다른종목|투자|종목|선정|제외|근거|이유|왜|조건|거래량")
_GUIDE = ("요청한 조건의 비교 자료를 확인할 수 없습니다. Bybit USDT 무기한 기준으로 "
          "‘BTC와 ETH 1시간봉 변화율 비교해줘’처럼 5분봉·15분봉·1시간봉 중 하나를 지정하세요.")
_SYMBOL = r"(?:(?:btc|eth|sol)(?:/?usdt)?|비트코인|이더리움|솔라나)"
_VOLATILITY = re.compile(
    r"(?:(?:hunter|헌터)(?:에게|한테)?)?(?:(?:bybit|바이비트)(?:의|에서)?)?"
    rf"(?P<assets>{_SYMBOL}(?:(?:와|과|및|,|·){_SYMBOL}){{0,2}})?"
    r"(?:무기한)?(?:의)?(?:5분봉)?(?:최근)?(?:10봉)?(?:의)?(?:rms)?변동성"
    r"(?:의)?(?:변화|증감)?(?:폭)?(?:를|을|은|는)?(?:비교|계산|검산)?"
    r"(?:해줘|알려줘|알려주세요|보여줘|어때|얼마야)?[.?？!]*"
)
_VOLATILITY_GUIDE = ("요청한 조건의 변동성 비교를 보류합니다. "
                     "‘BTC와 ETH, SOL 5분봉 변동성 변화 비교해줘’처럼 종목과 구간을 지정하세요.")
_PEER = r"(?:(?:eth|sol)(?:/?usdt)?|이더리움|솔라나)"
_SHIFT = re.compile(
    r"(?:(?:hunter|헌터)(?:에게|한테)?)?(?:(?:bybit|바이비트)(?:의|에서)?)?"
    r"(?:(?:btc(?:/?usdt)?|비트코인)(?:대비|기준|와|과|,|·)"
    rf"(?P<assets>{_PEER}(?:(?:와|과|및|,|·){_PEER})?))?"
    r"(?:무기한)?(?:의)?(?:5분봉)?(?:최근)?(?:5봉)?(?:의)?상대강도(?:의)?(?:전환|변화|증감)"
    r"(?:를|을|은|는)?(?:비교|계산|검산)?(?:해줘|알려줘|알려주세요|보여줘|어때|얼마야)?[.?？!]*"
)
_SHIFT_GUIDE = ("요청한 조건의 상대강도 비교를 보류합니다. "
                "‘BTC 대비 ETH, SOL 5봉 상대강도 전환 비교해줘’처럼 Bybit 5분봉 기준으로 질문하세요.")


def requested_peers(text):
    return [symbol for symbol, alias in (("ETHUSDT", "이더리움"), ("SOLUSDT", "솔라나"))
            if alias in text or symbol[:3].lower() in text]


def volatility_assets(text):
    """Only an explicit, single-market comparison can be routed as research."""
    match = _VOLATILITY.fullmatch(text)
    if not match:
        return None
    assets = match["assets"]
    if not assets:
        return ["BTCUSDT", *SYMBOLS]
    selected = requested_peers(assets)
    if "btc" in assets or "비트코인" in assets:
        selected.insert(0, "BTCUSDT")
    return selected if len(re.findall(_SYMBOL, assets)) == len(selected) else None


def _windows(close, count):
    start, middle, end = (datetime.fromtimestamp((close-n*I)//1000, timezone(timedelta(hours=9)))
                          for n in (2*count, count, 0))
    return (f"이전 {start:%Y-%m-%d %H:%M}~{middle:%Y-%m-%d %H:%M} KST, "
            f"최근 {middle:%Y-%m-%d %H:%M}~{end:%Y-%m-%d %H:%M} KST.")


def five_bar_ratios(bars):
    """Keep the same exact closes for rankings and relative-strength answers."""
    start, middle, end = (Fraction(str(bars[i]["close"])) for i in (-11, -6, -1))
    return middle / start, end / middle


def check_saved(frame, row):
    """Generic evidence and group briefings can quote the same stored ranking."""
    if not any("universe" in item for item in (row["metrics"], row["input_ids"], (frame or {}).get("inputs", {}))):
        return
    if not row["verifiable"]:
        # A genuine worker failure has no findings. Never rerun it or
        # accept a changed status as a way to retain unverified evidence.
        from agents.analysis_team import unavailable
        failure = unavailable(row["missing"][0], error=row["status"] == "ERROR")
        if any(row[key] != value for key, value in failure.items()):
            raise ValueError("RESEARCH_REPLAY_MISMATCH")
        return
    from agents.analysis_peer_frame import _reproduces
    if not frame or not _reproduces("HUNTER", frame, row):
        raise ValueError("RESEARCH_REPLAY_MISMATCH")


def _relative_shift(series, wanted, close):
    """Compare the two original five-bar signals without rounding or reranking."""
    def side(value):
        return "우위" if value > 0 else "열위" if value < 0 else "동률"

    btc_before, btc_after = five_bar_ratios(series["BTCUSDT"])
    output = ["Bybit USDT 무기한 · BTC 대비 5봉 상대강도. 각 25분 구간의 5분봉 종가 기준으로 "
              "종목 수익률에서 BTCUSDT 수익률을 뺐습니다.", _windows(close, 5)]
    for symbol in wanted:
        prior, recent = five_bar_ratios(series[symbol])
        previous, current = 100 * (prior - btc_before), 100 * (recent - btc_after)
        values = previous, current, current - previous
        before, after, delta = map(float, values)
        if any(not isfinite(value) or (value == 0 and exact != 0)
               for value, exact in zip((before, after, delta), values)):
            raise ValueError("INVALID_COMPARISON")
        output.append(f"{symbol} {before:+.8g}%p → {after:+.8g}%p · 증감 {delta:+.8g}%p · "
                      f"{side(before)} → {side(after)}.")
    output.append("우위는 BTC 대비 수익률이 높다는 뜻입니다. 기존 후보 순위와 투표는 유지합니다.")
    return " ".join(output)


def _volatility(series, close):
    """Two disjoint sets of ten returns, sharing only the boundary close."""
    output = ["Bybit USDT 무기한 · 5분봉 종가 단순 수익률 10개씩의 변동성(RMS).", _windows(close, 10)]
    with localcontext() as ctx:
        ctx.prec = 48
        for symbol, bars in series.items():
            prices = [Decimal(str(b["close"])) for b in bars[-21:]]
            if len(prices) != 21:
                raise ValueError()
            # Same RMS definition as APEX, with shorter windows for this
            # read-only comparison. No annualization or risk threshold.
            squares = [((b-a)*100/a)**2 for a, b in zip(prices, prices[1:])]
            before, after = ((sum(group)/10).sqrt() for group in (squares[:10], squares[10:]))
            output.append(f"{symbol} {before.normalize():.8g}% → {after.normalize():.8g}% · "
                          f"증감 {(after-before).normalize():+.8g}%p.")
    output.append("각 종목의 최근 값에서 이전 값을 뺐습니다. 연율화하지 않았으며 기존 후보 순위와 투표는 유지합니다.")
    return " ".join(output)


def compare(data, row, text, periods):
    """Leave ordinary five-bar rankings alone. Never use them as bucket returns."""
    if "상대강도" in text and re.search(r"전환|증감|변화(?!율)", text):
        match = _SHIFT.fullmatch(text)
        if not match:
            return _SHIFT_GUIDE
        assets = match["assets"]
        peers = requested_peers(assets) if assets else SYMBOLS
        if assets and len(re.findall(_PEER, assets)) != len(peers):
            return _SHIFT_GUIDE
        return _compare(data, row, ["BTCUSDT", *peers], shift=True)
    if re.search(r"변동성|volatility|rms|표준편차", text):
        assets = volatility_assets(text)
        if not assets:
            return _VOLATILITY_GUIDE
        return _compare(data, row, assets)
    wanted = requested_peers(text)
    if wanted or periods or "비교" in text:
        # Token lists alone cannot tell opening/closing order or the
        # comparison base. Do not price a cross or quote returns as prices.
        basis = text.replace("/usdt", "usdt").replace("시가대비종가", "")
        basis = re.sub(r"(?:btc(?:usdt)?|비트코인)대비", "", basis)
        if (re.search(r"시가|종가|마감가|가격|대비|/|(?:eth(?:usdt)?|sol(?:usdt)?|이더리움|솔라나)[이가은는을를의]?기준", basis)
                or (len(wanted) > 1 and "btc" not in text and "비트코인" not in text)):
            return _GUIDE
    if not periods:
        if not wanted and not re.search(r"비교|순위|상대강도|후보|다른종목", text):
            return None
        return _GUIDE if _WORDS.sub("", _LEGACY.sub("", text)) else None
    if len(periods) != 1 or periods[0] not in _COUNTS or _WORDS.sub("", text.replace(periods[0], "", 1)):
        return _GUIDE
    return _compare(data, row, ["BTCUSDT", *(wanted or SYMBOLS)], label=periods[0])


def _compare(data, row, assets, *, label=None, shift=False):
    """All studies require the same verified, time-aligned evidence."""
    wanted = [s for s in assets if s != "BTCUSDT"]
    if (row["source"] != "BYBIT" or row["market_status"] != "CURRENT"
            or not row["verifiable"] or (wanted and "universe" not in row["input_ids"])):
        return "이 회차에 같은 마감 시각의 검증된 Bybit 종목 자료가 없어 비교를 보류합니다."

    from agents.analysis_audit_score import _round
    from agents.analysis_peer_frame import _reproduces
    from agents.analysis_team import _ms
    try:
        asof, close = row["asof_ms"], row["close_ms"]
        original = {"source": row["source"], "close_ms": close, **data}
        bars, _ = _round(original, _ms(data["asof"]) if "asof" in data else asof, "CURRENT")
        universe = data["frame"]["inputs"].get("universe", {})
        if not _reproduces("HUNTER", data["frame"], row):
            raise ValueError()
        verified = {r["symbol"]: r for r in row["metrics"].get("universe", ())}
        missing = [s for s in wanted if s not in verified]
        if missing:
            return f"{', '.join(missing)} · 같은 시각에 검증된 자료가 없어 비교를 보류합니다."
        series = {"BTCUSDT": bars} if "BTCUSDT" in assets else {}
        for symbol in wanted:
            if not valid(universe[symbol], "BYBIT", symbol, close, asof):
                raise ValueError()
            series[symbol] = universe[symbol]["bars"]

        if shift:
            return _relative_shift(series, wanted, close)
        if label is None:
            return _volatility(series, close)
        count = _COUNTS[label]
        end = close - close % (count * I)
        changes = {}
        with localcontext() as ctx:
            ctx.prec = 48
            for symbol, rows in series.items():
                stop = len(rows) - (close-end)//I
                if stop < count:
                    return f"비교 종목의 저장 구간에 완전한 {label}이 없어 계산을 보류합니다. 미완성 봉은 사용하지 않습니다."
                start, last = rows[stop-count], rows[stop-1]
                if start["timestamp_ms"] != end-count*I or last["timestamp_ms"]+I != end:
                    raise ValueError()
                opening = Decimal(str(start["open"]))
                changes[symbol] = 100 * (Decimal(str(last["close"])) - opening) / opening
            at = datetime.fromtimestamp(end//1000, timezone(timedelta(hours=9)))
            btc = changes["BTCUSDT"]
            output = [f"Bybit USDT 무기한 · {at:%Y-%m-%d %H:%M} KST 마감 · 확정 {label}의 시가 대비 종가 변화율.",
                      f"BTCUSDT {btc:+.8g}%."]
            for symbol in wanted:
                change = changes[symbol]
                output.append(f"{symbol} {change:+.8g}% · BTC 대비 {change-btc:+.8g}%p.")
        output.append("같은 구간의 변화율 차이만 비교합니다. 기존 후보 순위와 투표는 유지합니다.")
        return " ".join(output)
    except (LookupError, TypeError, ValueError, ArithmeticError, OSError, AttributeError):
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None

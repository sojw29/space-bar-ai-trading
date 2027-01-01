"""Read-only HUNTER comparisons on the selected round's aligned closed bars."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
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


def requested_peers(text):
    return [symbol for symbol, alias in (("ETHUSDT", "이더리움"), ("SOLUSDT", "솔라나"))
            if alias in text or symbol[:3].lower() in text]


def compare(data, row, text, periods):
    """Leave ordinary five-bar rankings alone. Never use them as bucket returns."""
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
    label = periods[0]
    count = _COUNTS[label]
    wanted = wanted or SYMBOLS
    if (row["source"] != "BYBIT" or row["market_status"] != "CURRENT"
            or not row["verifiable"] or "universe" not in row["input_ids"]):
        return "이 회차에 같은 마감 시각의 검증된 Bybit 종목 자료가 없어 비교를 보류합니다."

    from agents.analysis_audit_score import _round
    from agents.analysis_peer_frame import _reproduces
    try:
        asof, close = row["asof_ms"], row["close_ms"]
        original = {"source": row["source"], "close_ms": close, **data}
        bars, _ = _round(original, asof, "CURRENT")
        universe = data["frame"]["inputs"]["universe"]
        if not _reproduces("HUNTER", data["frame"], row):
            raise ValueError()
        verified = {r["symbol"] for r in row["metrics"].get("universe", ())}
        missing = [s for s in wanted if s not in verified]
        if missing:
            return f"{', '.join(missing)} · 같은 시각에 검증된 자료가 없어 비교를 보류합니다."
        series = {"BTCUSDT": bars}
        for symbol in wanted:
            if not valid(universe[symbol], "BYBIT", symbol, close, asof):
                raise ValueError()
            series[symbol] = universe[symbol]["bars"]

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

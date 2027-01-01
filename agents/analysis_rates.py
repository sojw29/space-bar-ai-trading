"""Read-only NOVA observations from the New York Fed's latest reference rates.

An effective date is not a publication time. Only an already received pair
can be included in a frozen meeting. No retrieval or trading occurs here.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from math import isfinite
from zoneinfo import ZoneInfo

from agents.analysis_team import finding, unavailable
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


URL = "https://markets.newyorkfed.org/api/rates/all/latest.json"
MAX_AGE_MS = 2 * 60 * 60 * 1000
_RATES = ("effr_pct", "sofr_pct", "target_low_pct", "target_high_pct")
_FIELDS = {"source", "effective_date", "received_ms", "effr_revision", "sofr_revision", *_RATES}
_GAP_FIELDS = {"source", "status", "received_ms", "effr_date", "sofr_date"}
_LABELS = {"EMPTY": "표시 없음", "FLAGGED": "수정 표시", "UNKNOWN": "확인 불가"}
_INVALID = (KeyError, TypeError, ValueError, ArithmeticError, OSError)


class RateDateGap(ValueError):
    """Both rows passed validation, but a spread would join different dates."""

    def __init__(self, receipt):
        super().__init__("INVALID_NYFED_RATES")
        self.receipt = receipt


def _dates(received_ms, asof_ms, *days):
    effective = [date.fromisoformat(day) for day in days]
    try:
        ny = ZoneInfo("America/New_York")
    except _INVALID:
        return None
    return all(day.isoformat() == raw
               and all(1 <= (datetime.fromtimestamp(ms//1000, ny).date() - day).days <= 5
                       for ms in (received_ms, asof_ms))
               for day, raw in zip(effective, days))


def valid_gap(receipt, close_ms, asof_ms):
    """A mismatch explains missing coverage only within the receiving slot."""
    try:
        return (type(receipt) is dict and receipt.keys() == _GAP_FIELDS
                and receipt["source"] == "NYFED" and receipt["status"] == "DATE_MISMATCH"
                and all(type(t) is int and t > 0 for t in (close_ms, asof_ms, receipt["received_ms"]))
                and close_ms % INTERVAL_MS == 0
                and close_ms <= receipt["received_ms"] <= asof_ms < close_ms + INTERVAL_MS
                and receipt["effr_date"] != receipt["sofr_date"]
                and _dates(receipt["received_ms"], asof_ms, receipt["effr_date"], receipt["sofr_date"]) is True)
    except _INVALID:
        return False


def gap_label(receipt):
    """Format a previously validated date mismatch without quoting either rate."""
    return f"뉴욕 연은 적용일 불일치 · EFFR {receipt['effr_date']} · SOFR {receipt['sofr_date']}"


def _values(receipt):
    return (all(receipt[k] in _LABELS for k in ("effr_revision", "sofr_revision"))
            and all(type(receipt[k]) in (int, float) and isfinite(receipt[k])
                    and -100 < receipt[k] <= 100 for k in _RATES)
            and receipt["target_low_pct"] <= receipt["target_high_pct"])


def valid(receipt, close_ms, asof_ms):
    """Admit only when the receipt and both New York dates were verified."""
    return _check(receipt, close_ms, asof_ms) is True


def _check(receipt, close_ms, asof_ms):
    """None distinguishes missing local timezone data from a rejected receipt."""
    try:
        if (type(receipt) is not dict or receipt.keys() != _FIELDS or receipt["source"] != "NYFED"
                or any(type(t) is not int or t <= 0 for t in (close_ms, asof_ms, receipt["received_ms"]))
                or close_ms % INTERVAL_MS or not close_ms <= asof_ms < close_ms + INTERVAL_MS
                or not 0 <= asof_ms - receipt["received_ms"] <= MAX_AGE_MS
                or not _values(receipt)):
            return False
        return _dates(receipt["received_ms"], asof_ms, receipt["effective_date"])
    except _INVALID:
        return False


def parse(raw, received_ms):
    """Keep exactly one same-date EFFR / SOFR pair. Never retain provider text."""
    try:
        rows = raw["refRates"]
        if type(rows) is not list or not 2 <= len(rows) <= 64 or type(received_ms) is not int:
            raise ValueError()
        selected = {}
        for row in rows:
            if type(row) is not dict or type(row["type"]) is not str:
                raise ValueError()
            name = row["type"]
            if name in ("EFFR", "SOFR"):
                if name in selected:
                    raise ValueError()
                selected[name] = row
        effr, sofr = selected["EFFR"], selected["SOFR"]
        markers = {"": "EMPTY", "*": "FLAGGED", None: "UNKNOWN"}
        receipt = dict(source="NYFED", received_ms=received_ms, effective_date=effr["effectiveDate"],
                       effr_pct=effr["percentRate"], sofr_pct=sofr["percentRate"],
                       target_low_pct=effr["targetRateFrom"], target_high_pct=effr["targetRateTo"],
                       effr_revision=markers[effr.get("revisionIndicator")],
                       sofr_revision=markers[sofr.get("revisionIndicator")])
        close = received_ms - received_ms % INTERVAL_MS
        if effr["effectiveDate"] != sofr["effectiveDate"]:
            gap = dict(source="NYFED", status="DATE_MISMATCH", received_ms=received_ms,
                       effr_date=effr["effectiveDate"], sofr_date=sofr["effectiveDate"])
            if _values(receipt) and valid_gap(gap, close, received_ms):
                raise RateDateGap(gap)
        elif valid(receipt, close, received_ms):
            return receipt
    except RateDateGap:
        raise
    except _INVALID:
        pass
    raise ValueError("INVALID_NYFED_RATES")


def calculate(obs, base):
    """Supplement only the current NOVA result, preserving the original RSS path."""
    if (obs.get("agent") != "NOVA" or obs.get("source") != "BYBIT" or obs.get("symbol") != "BTCUSDT"
            or obs.get("status") != "CURRENT" or base["status"] == "ERROR"):
        return base
    rates = obs["inputs"].get("macro")
    checked = _check(rates, obs.get("close_ms"), obs.get("asof_ms"))
    if checked is None:
        # An isolated worker may lack the server's time zone database. Record
        # this failure so review never retries it as a different RSS opinion.
        return unavailable("뉴욕 시간대 자료를 읽지 못해 금리 적용일을 검증할 수 없습니다.", error=True)
    if not checked:
        return base
    effr, sofr, low, high = (rates[k] for k in _RATES)
    spread = float((Decimal(str(sofr)) - Decimal(str(effr))) * 100)
    position = "하단 미만" if effr < low else "상단 초과" if effr > high else "범위 안"
    received = datetime.fromtimestamp(rates["received_ms"]/1000, timezone.utc)
    stamp = received.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    metrics = dict(rates, spread_bps=spread)
    evidence = [
        f'뉴욕 연방준비은행 · 뉴욕 기준 적용일 {rates["effective_date"]} · 서버 수신 {stamp}',
        f"실효 연방기금금리(EFFR) {effr:g}% · 목표 {low:g}~{high:g}% · {position}",
        f"담보부 익일물 금리(SOFR) {sofr:g}% · SOFR에서 EFFR를 뺀 차이 {spread:+g}bp",
        f'수정 여부 · EFFR {_LABELS[rates["effr_revision"]]} · SOFR {_LABELS[rates["sofr_revision"]]}',
    ]
    counter = ["두 시장은 담보와 거래 참여자가 달라 금리 차이만으로 BTC 자금 흐름을 판정할 수 없습니다.",
               "수정 표시가 비어 있어도 향후 정정 가능성이 있습니다."]
    scenarios = [f"다음 적용일의 금리 차이가 {spread:+g}bp보다 커지면 국채 담보 수급과 거래량을 대조합니다.",
                 "EFFR가 목표 범위를 벗어나면 연준의 정책 결정과 해당 적용일의 정정 공지를 확인합니다."]
    missing = ["공식 발표 시각과 전체 수정 이력", "발표 전 시장 예상치", "같은 시점의 BTC 반응"]
    if base["family"] == "NEWS" and base["status"] == "PARTIAL":
        metrics.update(base["metrics"])
        evidence.extend(base["evidence"])
        counter.extend(base["counter"])
        scenarios.extend(base["scenarios"])
    else:
        missing.append("검증된 통화정책·물가 관련 RSS 제목")
    return finding(f'뉴욕 연은 {rates["effective_date"]} 적용 · EFFR {effr:g}% · SOFR {sofr:g}% · 차이 {spread:+g}bp',
                   metrics=metrics, evidence=evidence, counter=counter, scenarios=scenarios,
                   invalid_if=["수신 후 2시간 또는 적용일 기준 뉴욕 현지 5일이 지나면 새 자료가 필요합니다.",
                               "정정 또는 적용일 변경 시 두 금리와 목표 범위를 다시 대조합니다."],
                   uncertainty="적용일과 수신 시각만 확인했습니다. 실제 발표 시각과 BTC 가격 영향은 미확인입니다.",
                   missing=missing, family="MACRO", status="PARTIAL")


def annotate_gap(obs, base):
    """After RSS processing, preserve both causes without adding a vote or metric."""
    gap = obs["inputs"]["macro"]
    if (type(gap) is not dict or gap.get("status") != "DATE_MISMATCH" or obs["agent"] != "NOVA"
            or obs["source"] != "BYBIT" or obs["symbol"] != "BTCUSDT"
            or obs["status"] != "CURRENT" or base["status"] == "ERROR"):
        return base
    if not valid_gap(gap, obs["close_ms"], obs["asof_ms"]):
        return unavailable("뉴욕 연은 금리 적용일을 검증할 수 없습니다.", error=True)
    received = datetime.fromtimestamp(gap["received_ms"]/1000, timezone(timedelta(hours=9)))
    stamp = received.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    detail = f"{gap_label(gap)} · 서버 수신 {stamp} KST"
    retry = "다음 5분봉 마감 후 데이터를 새로고침하고 적용일이 같아지면 새 회의에서 비교하세요."
    result = dict(base, missing=[detail, *base["missing"], retry])
    if base["status"] == "INSUFFICIENT":
        result["summary"] = "두 금리 적용일이 달라 EFFR와 SOFR의 차이를 계산하지 않았습니다."
    return result


def check_saved(frame, nova):
    """Verify the entire new NOVA projection when a gap or curve is attached."""
    from agents.analysis_team import canonical, identity
    try:
        inputs = frame["inputs"]
        for key in ("macro", "treasury", "cpi", "empsit", "fx", "ecb_policy", "broad_dollar"):
            if key in inputs or key in nova["input_ids"]:
                if identity(inputs[key]) != nova["input_ids"][key]:
                    raise ValueError()
        if "broad_dollar" in inputs or "broad_dollar" in nova["metrics"]:
            from agents import analysis_broad_dollar, analysis_dollar_evidence
            if not analysis_broad_dollar.valid(inputs["broad_dollar"], frame["close_ms"], frame["asof_ms"]):
                raise ValueError()
            analysis_dollar_evidence.check(nova)
        if "ecb_policy" in inputs or "ecb_policy" in nova["metrics"]:
            from agents import analysis_policy_evidence, analysis_policy_rates
            if not analysis_policy_rates.valid(inputs["ecb_policy"], frame["close_ms"], frame["asof_ms"]):
                raise ValueError()
            analysis_policy_evidence.check(nova)
        if "fx" in inputs or "fx" in nova["metrics"]:
            from agents import analysis_fx, analysis_fx_evidence
            if not analysis_fx.valid(inputs["fx"], frame["close_ms"], frame["asof_ms"]):
                raise ValueError()
            analysis_fx_evidence.check(nova)
        releases = {"cpi", "empsit"}.intersection(inputs)
        if releases or {"cpi", "empsit"}.intersection(nova["metrics"]):
            from agents import analysis_bls, analysis_bls_evidence
            for key in releases:
                if not analysis_bls.valid(key, inputs[key], frame["close_ms"], frame["asof_ms"]):
                    raise ValueError()
            analysis_bls_evidence.check(nova)
        if "treasury" in inputs:
            from agents import analysis_treasury
            if not analysis_treasury.valid(inputs["treasury"], frame["close_ms"], frame["asof_ms"]):
                raise ValueError()
        elif "treasury" in nova["metrics"]:
            raise ValueError()
        if "macro" in inputs:
            item = inputs["macro"]
            if type(item) is dict and item.keys() == _FIELDS:
                if not releases and not {"treasury", "fx", "ecb_policy", "broad_dollar"}.intersection(inputs):
                    return  # Preserve the original numeric receipt's replay path.
                if not valid(item, frame["close_ms"], frame["asof_ms"]):
                    raise ValueError()
            elif not valid_gap(item, frame["close_ms"], frame["asof_ms"]):
                raise ValueError()
        if frame["status"] != "CURRENT" or frame["source"] != "BYBIT" or frame["symbol"] != "BTCUSDT":
            raise ValueError()
        if nova["status"] == "ERROR":
            if nova["verifiable"] or nova["metrics"]:
                raise ValueError()
            return
        from agents.analysis_peer_frame import calculate as compute
        from agents.analysis_research_roles import ResearchAgent
        agent = ResearchAgent("NOVA")
        expected = agent.analyze(agent.observe(frame), compute)
        if canonical(expected) != canonical(nova):
            raise ValueError()
    except _INVALID:
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None

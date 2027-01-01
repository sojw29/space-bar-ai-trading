"""Period-specific MEMORY answers using only the selected round's private evidence."""
from collections import Counter
from datetime import timedelta
from math import fsum, isclose
import re

from agents.analysis_entry_memory import flat_before_cost
from agents.analysis_schedule_timing import _kst
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS

_REALIZED = re.compile(
    r"(?:memory(?:에게|한테)?)?당시개인원장기준(?:누적|부분매도포함)실현(?:순)?손익"
    r"(?:은|는|이|을)?(?:알려줘|알려주세요|보여줘|보고해줘|정리해줘|얼마야?)?[?？.!。]*"
)
_ALL_SUBMISSIONS = re.compile(
    r"(?:memory(?:에게|한테)?)?당시개인원장기준전체(?:(?:7인)?제출(?:결과|성과)|손익)"
    r"(?:은|는|을|를)?(?:알려줘|알려주세요|보여줘|보고해줘|분석해줘|정리해줘)?[?？.!。]*"
)
_ALIASES = {"금일": "오늘", "전일": "어제", "금주": "이번주", "전주": "지난주", "금월": "이번달", "전월": "지난달"}
_CALENDAR = "|".join((*_ALIASES, *_ALIASES.values()))
_ASK_END = r"(?:은|는|이|가|을|를)?(?:분석해줘|분석해주세요|알려줘|알려주세요|얼마야?|보여줘|보고해줘|뭐야|정리해줘)?[?？.!。]*"
_FILL_PERIOD = re.compile(
    rf"(?:memory(?:에게|한테)?)?당시개인원장기준({_CALENDAR})(?:의)?"
    r"(?:개인)?(?:모의)?(?:매매|거래|원장)?(?:부분매도포함)?실현(?:순)?(?:손익|수익|손실(?:원인|이유|내역)?)"
    + _ASK_END
)
_REQUEST = re.compile(
    rf"(?:memory(?:에게|한테)?)?(당시개인원장기준)?({_CALENDAR})(?:의)?"
    r"(?:개인)?(?:모의)?(?:매매|거래|원장)?(?:전량)?"
    r"(?:청산(?:원인|이유|내역)?|(?:청산|실현)?(?:순손익|손익|수익|손실(?:원인|이유|내역)?|비용|수수료|슬리피지|스프레드))"
    + _ASK_END
)
# An unsupported date must not fall through to the latest settlement. This
# broader detector can decline a question, never select a ledger interval.
_PERIOD = re.compile(
    r"누적실현|부분매도포함|"
    rf"(?:{_CALENDAR})(?!문)|그제|그저께|내일|올해|작년|내년|지난해|"
    r"(?:이번|지난|다음)(?:주(?!문)|달|분기)|[월화수목금토일]요일|일주일|"
    r"\d+(?:년(?!물)|개월|월|주|일|시(?:간)?|분|초)|\d{1,4}[-./:]\d{1,2}"
)
_FINANCIAL = re.compile(r"청산|손실|손익|수익|비용|수수료|슬리피지|스프레드")


def requested_period(question):
    """Require an explicit ledger scope to read every earlier filing in the account."""
    text = "".join(question.casefold().split())
    if _REALIZED.fullmatch(text):
        return "누적실현", True
    if _ALL_SUBMISSIONS.fullmatch(text):
        return "전체", True
    # Only explicit personal-ledger realized P&L uses execution dates.
    # Unqualified and full-close requests keep their settlement periods.
    if match := _FILL_PERIOD.fullmatch(text):
        return _ALIASES.get(match[1], match[1]), "SELL_FILLS"
    # An unqualified spread belongs to FLOW's book, not the owner's fills.
    if "스프레드" in text and not re.search("개인|모의|매매|거래|원장|청산|실현", text):
        return None
    match = _REQUEST.fullmatch(text)
    return (_ALIASES.get(match[2], match[2]), bool(match[1])) if match else None


def scoped(text):
    """Detect a requested time span defensively. Never grant access from a partial match."""
    return bool(_PERIOD.search(text) and _FINANCIAL.search(text))


def _bounds(period, cutoff):
    now = _kst(cutoff)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    monday = day - timedelta(days=day.weekday())
    month = day.replace(day=1)
    return {
        "오늘": (day, now),
        "어제": (day - timedelta(days=1), day),
        "이번주": (monday, now),
        "지난주": (monday - timedelta(days=7), monday),
        "이번달": (month, now),
        "지난달": ((month - timedelta(days=1)).replace(day=1), month),
    }[period]


def _describe(rows):
    if not rows:
        return "이 기간에 확인된 개인 모의 전량 청산이 없습니다. 미체결·보유·부분 매도는 제외합니다."
    losses = [r for r in rows if r["net"] < 0]
    price = sum(r["gross"] < 0 and not flat_before_cost(r) for r in losses)

    def total(field):
        return fsum(r[field] for r in rows)

    details = (f'개인 모의 전량 청산 {len(rows)}건 중 손실 {len(losses)}건. '
               f'비용 전 {total("gross"):+.9g} USDT · 실현 순손익 {total("net"):+.9g} USDT. '
               f'수수료 {total("fees"):.9g} · 스프레드 {total("spread"):.9g} · '
               f'슬리피지 {total("slippage"):.9g} USDT. ')
    if losses:
        cited = min(losses, key=lambda r: (r["net"], r["sync_seq"]))
        details += (f'비용 전부터 손실 {price}건 · 비용 반영 후 손실 전환 {len(losses)-price}건. '
                    '최대 손실은 ')
    else:
        cited = max(rows, key=lambda r: (r["closed_ms"], r["sync_seq"]))
        details += "최근 청산은 "
    details += (f'7인 제출 #{cited["submission"]} · 청산 기록 #{cited["sync_seq"]} '
                f'({_kst(cited["closed_ms"]):%Y-%m-%d %H:%M} KST) · {cited["net"]:+.9g} USDT. ')
    return details + "미체결·보유·부분 매도는 제외합니다."


def _attribution(rows, outside=None):
    """A full exit belongs to exactly one authenticated LONG entry.

    Count the price result once per exit, even when the same candle has
    several ballots. Never infer a pending grade from the execution prices.
    """
    scored = [r for r in rows if r["grade"] == "SCORED"]
    # These grades already use the selected round's strict cutoff. An
    # elapsed window does not establish that its prices can be recovered.
    waiting = sum(r["grade"] == "PENDING" for r in rows)
    elapsed = [r for r in rows if r["grade"] == "READY"]
    pending = waiting + len(elapsed)
    old = len(rows) - len(scored) - pending
    prefix = "청산 거래 중 " if outside is None else f"제출 원본이 최근 기억 밖 {outside}건 · "
    text = prefix + f"평가 전 {pending}건"
    if pending:
        text += f" (기간 대기 {waiting}건 · 마감 후 미평가 {len(elapsed)}건)"
    text += f" · 평가 기준 미확인 {old}건."
    if elapsed:
        first = min(elapsed, key=lambda r: (r["end_ms"], r["submission"]))
        text += (f' 가장 이른 미평가 구간 · 제출 #{first["submission"]} · 청산 기록 #{first["sync_seq"]} · '
                 f'6봉 마감 {_kst(first["end_ms"]):%Y-%m-%d %H:%M} KST.')
        if outside is not None:  # The all-submissions report already explains this check.
            text += " 전체 감사에서 시세와 저장 여유를 확인하세요."
    if scored:
        hits = [r for r in scored if r["change_pct"] > 0]
        losses = [r for r in hits if r["net"] < 0]
        price = sum(r["gross"] < 0 and not flat_before_cost(r) for r in losses)
        reversals = sum(r["change_pct"] <= 0 and r["net"] > 0 for r in scored)
        example = min(hits or scored, key=lambda r: (r["net"], r["sync_seq"]))
        text += (f" 청산한 거래의 6봉 상승 적중 {len(hits)}/{len(scored)}건 · 적중 후 순손실 {len(losses)}건."
                 f" 이 중 가격 하락 {price}건 · 비용 손실 {len(losses)-price}건. 오판 후 순이익 {reversals}건."
                 f' 대조 사례 · 제출 #{example["submission"]} · 평가 #{example["audit_seq"]} '
                 f'({example["change_pct"]:+.7g}%) · 청산 기록 #{example["sync_seq"]} '
                 f'({example["net"]:+.9g} USDT). 가격 평가 구간과 보유 기간은 다를 수 있습니다.')
    return text


def _unplaced(events, signals, items):
    """Count each orderless submission once, using only its own published check."""
    skipped = {item["seq"]: item for item in items if item["state"] == "NO_ORDER"}
    if not skipped:
        return ""
    groups, checks = Counter(), Counter()
    for signal in signals:
        seq = signal["seq"]
        if seq not in skipped:
            continue
        if signal["source"] == "CSV":
            groups["CSV"] += 1
            continue
        # WAIT can also be an error sentinel. Do not present an unverified
        # ballot, a late submission or a missing price basis as a decision.
        if (signal["status"] not in ("PENDING", "READY", "SCORED") or
                events[seq-1]["data"]["rows"]["COMMANDER"]["status"] != "COMPLETE"):
            groups["UNKNOWN"] += 1
            continue
        groups[signal["decision"]] += 1
        if signal["decision"] != "LONG":
            continue
        screening = skipped[seq].get("screening")
        if not screening:
            checks["UNKNOWN"] += 1
        elif screening["reason"] == "READY":
            # A fresh quote can pass after an earlier veto or cancelled buy.
            checks[screening["block"]["reason"] if "block" in screening else "READY"] += 1
        elif screening["reason"] in ("PAPER_STALE", "STALE_MARKET", "MISSING_LEDGER",
                                     "INVALID_BARS", "INVALID_LEDGER", "INVALID_POLICY", "CALCULATION_FAILED"):
            checks["DATA"] += 1
        else:
            checks["DENIED"] += 1
    detail = (f'미주문 내역 · 과거 CSV {groups["CSV"]}건 · Bybit 관망 {groups["WAIT"]}건 · '
              f'하락 {groups["SHORT"]}건 · 상승 {groups["LONG"]}건')
    if groups["UNKNOWN"]:
        detail += f' · 판단 미확인 {groups["UNKNOWN"]}건'
    if not checks:
        return detail + ". "
    return (detail + f'. 상승 미주문 심사 · 당시 제한 없이 통과 {checks["READY"]}건 · '
            f'같은 봉 선행 매수 {checks["USED"]}건 · 같은 봉 SHIELD 거부 {checks["SHIELD_VETO"]}건 · '
            f'심사 미통과 {checks["DENIED"]}건 · 자료·검산 문제 {checks["DATA"]}건 · '
            f'기록 미확인 {checks["UNKNOWN"]}건. 미주문 사유는 단정할 수 없습니다. ')


def _overview(events, cutoff):
    """Use the same order attribution as Outcomes, without inferring reasons for no order."""
    from agents.analysis_audit_stats import latest_disjoint
    from agents.analysis_trade_review import _outcomes

    # One ledger replay. No re-screening, rounding of partial fills or
    # cross-joining the six-bar forecasts to orders sharing the same candle.
    report, _ = _outcomes(events, cutoff-1, include_screenings=True)
    signals = [s for s in report["audit"]["items"] if s["kind"] == "SUBMIT"]
    sources = Counter(s["source"] for s in signals)
    states = Counter(i["state"] for i in report["items"])
    grades = Counter(s["status"] for s in signals)
    forecasts = []
    for signal in signals:
        if signal["status"] == "SCORED":
            chair, = (row for row in signal["rows"] if row["agent"] == "COMMANDER")
            if chair["direction"] in ("LONG", "SHORT") and type(chair["hit"]) is bool:
                forecasts.append((signal, chair["hit"]))
    selected, duplicates, overlaps = latest_disjoint(forecasts)
    neutral = grades["SCORED"] - len(forecasts)
    accuracy = (f'방향 적중 {sum(hit for _, hit in selected)}/{len(selected)}건'
                if selected else "방향 표본 없음")
    # READY only dates the window. This historical read neither fetches the
    # missing prices nor checks whether a new receipt would fit the journal.
    pending = "미평가 건은 시세와 저장 여유를 별도로 확인해야 합니다. " if grades["READY"] else ""
    return (
        f'당시 개인 원장 기준 · 전체 7인 제출 {len(signals)}건 · '
        f'{_kst(cutoff):%Y-%m-%d %H:%M} KST 마감 전 기록 기준. '
        f'출처 · Bybit {sources["BYBIT"]}건 · CSV {sources["CSV"]}건. '
        f'주문 없음 {states["NO_ORDER"]}건 · 매수 대기 {states["PENDING"]}건 · '
        f'미체결 종료 {states["UNFILLED"]}건 · 보유 {states["HELD"]}건 · '
        f'매도 중 {states["EXITING"]}건 · 청산 완료 {states["CLOSED"]}건. '
        f'{_unplaced(events, signals, report["items"])}'
        f'가격 평가 · 완료 {grades["SCORED"]}건 · 기간 대기 {grades["PENDING"]}건 · '
        f'마감 후 미평가 {grades["READY"]}건 · 과거 자료 {grades["ARCHIVE"]}건 · '
        f'제출 지연 {grades["LATE"]}건 · 기준 미확인 {grades["UNPINNED"]}건. {pending}'
        f'평가 구간 · 6봉 방향 예측 중 동일 구간 중복 {duplicates}건 · 겹침 {overlaps}건 제외. '
        f'COMMANDER · 평가 완료 중 관망 {neutral}건 · 최신 방향 우선 · {accuracy}. '
        '전량 청산 손익은 가격 평가와 별도로 제출별 실제 모의 체결만 합산합니다. '
        + _describe(report["settlements"])
        + (" " + _attribution(report["settlements"]) if report["settlements"] else "")
    )


def _realized(events, cutoff):
    """Reconcile the private ledger without turning partial exits into closed trades."""
    from agents.analysis_meeting_agenda import _partial_sale
    from agents.analysis_trade_review import _outcomes

    report, book = _outcomes(events, cutoff-1)
    settled = report["settlements"]
    closed = fsum(r["net"] for r in settled)
    total = book["realized"]
    active = [i for i in report["items"] if i["sold"] and i["state"] != "CLOSED"]
    if active:
        item, = active  # Only one position can be open in the private book.
        orders = [o for o in report["orders"] if o["submission"] == item["seq"]]
        partial = _partial_sale(orders, settled, book)
        if not partial:
            raise ValueError("RESEARCH_REPLAY_MISMATCH")
    elif not isclose(total, closed, rel_tol=1e-12, abs_tol=1e-8):
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    else:
        partial = "미종결 매도 체결 없음"
    text = f'당시 개인 원장 기준 · {_kst(cutoff):%Y-%m-%d %H:%M} KST 마감 전 기록 기준. '
    if not settled and not active:
        return text + "개인 모의 매도 체결 기록이 없습니다."
    if settled:
        latest = settled[0]
        text += (f'전량 청산 {len(settled)}건 · 순손익 {closed:+.9g} USDT. '
                 f'최근 청산 · 7인 제출 #{latest["submission"]} · 청산 기록 #{latest["sync_seq"]}. ')
    else:
        text += "전량 청산 0건. "
    return text + f"{partial}. 누적 실현 순손익 {total:+.9g} USDT. 미실현 손익은 제외합니다."


def _sell_fills(events, cutoff):
    """Reconcile each sale before selecting a period, including reissued orders."""
    from agents.analysis_trade_review import _outcomes

    report, book = _outcomes(events, cutoff-1)
    orders = {o["seq"]: o for o in report["orders"]}
    closed = {r["submission"]: r for r in report["settlements"]}
    # An order's last transition may post later than its first partial sale.
    # A delayed sync can itself contain several fills across a KST boundary.
    syncs = {bar["timestamp_ms"] + INTERVAL_MS: event for event in events if event["kind"] == "PAPER_SYNC"
             for bar in event["data"]["bars"]}
    rows = []
    for item in report["items"]:
        if not item["sold"]:
            continue
        # One buy per submission. All purchases precede the first sale.
        # V147 allocates deferred entry fees in proportion to quantity sold.
        # Spread and slippage are already in each executed price.
        # Preserve V147's exact update order. Even a single price*qty/qty
        # round trip can reverse the sign of an almost flat realization.
        held = average = deferred = 0.
        for buy in orders[item["buy_seq"]]["history"]:
            amount = buy["quantity"]
            if amount:
                average = ((average * held + buy["price"] * amount) / (held + amount)
                           if held else buy["price"])
                held += amount
                deferred += buy["fee"]
        cycle = []
        for seq in item["sell_seqs"]:
            for fill in orders[seq]["history"]:
                quantity = fill["quantity"]
                if not quantity:
                    continue  # Cancellation and expiry are never sales.
                at = fill["at_ms"]
                sync = syncs[at]
                if not (seq < sync["seq"] <= orders[seq]["event_seq"] and at <= sync["created_ms"] < cutoff):
                    raise ValueError("RESEARCH_REPLAY_MISMATCH")
                if not 0 < quantity <= held:
                    raise ValueError("RESEARCH_REPLAY_MISMATCH")
                entry_fee = deferred * (quantity / held)
                gross = (fill["price"] - average) * quantity
                net = gross - entry_fee - fill["fee"]
                deferred -= entry_fee
                held -= quantity
                if held <= 1e-12:
                    held = deferred = 0.
                cycle.append(dict(submission=item["seq"], sell=seq, at_ms=at, quantity=quantity,
                                  entry_fee=entry_fee, exit_fee=fill["fee"], gross=gross, net=net,
                                  sync_seq=sync["seq"], recorded_ms=sync["created_ms"]))
        if (held == 0.) != (item["state"] == "CLOSED"):
            raise ValueError("RESEARCH_REPLAY_MISMATCH")
        if item["state"] == "CLOSED":
            settlement = closed[item["seq"]]
            if (not isclose(fsum(r["net"] for r in cycle), settlement["net"], rel_tol=1e-12, abs_tol=1e-8)
                    or cycle[-1]["sync_seq"] != settlement["sync_seq"]):
                raise ValueError("RESEARCH_REPLAY_MISMATCH")
        rows.extend(cycle)
    if not isclose(fsum(r["net"] for r in rows), book["realized"], rel_tol=1e-12, abs_tol=1e-8):
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    return rows


def _fill_report(events, cutoff, start, end):
    rows = [row for row in _sell_fills(events, cutoff) if start <= _kst(row["at_ms"]) < end]
    if not rows:
        return "이 기간에 확인된 개인 모의 매도 체결이 없습니다."
    last = max(rows, key=lambda r: r["at_ms"])

    def total(key):
        return fsum(row[key] for row in rows)

    gains = [row["net"] for row in rows if row["net"] > 0]
    losses = [row for row in rows if row["net"] < 0]
    before_fees = sum(row["gross"] < 0 for row in losses)
    return (f'매도 체결 {len(rows)}건 · {total("quantity"):.9g} BTC · 실현 순손익 {total("net"):+.9g} USDT. '
            f'수익 {len(gains)}건 · {fsum(gains):+.9g} USDT, '
            f'손실 {len(losses)}건 · {fsum(row["net"] for row in losses):+.9g} USDT. '
            f'수수료 전부터 손실 {before_fees}건, 수수료 반영 후 손실 전환 {len(losses)-before_fees}건. '
            f'배분 매수 수수료 {total("entry_fee"):.9g} USDT · 매도 수수료 {total("exit_fee"):.9g} USDT. '
            '기간 내 매도분만 합산했습니다. 수수료는 순손익에, 스프레드와 슬리피지는 체결가에 반영했습니다. '
            f'최근 체결 · 7인 제출 #{last["submission"]} · 매도 #{last["sell"]} · '
            f'{_kst(last["at_ms"]):%Y-%m-%d %H:%M} KST · {last["quantity"]:.9g} BTC · '
            f'{last["net"]:+.9g} USDT. 정산 기록 #{last["sync_seq"]} · '
            f'{_kst(last["recorded_ms"]):%Y-%m-%d %H:%M:%S} KST. 미실현 손익은 제외합니다.')


def answer(request, agent, data, history):
    """Only an explicit ledger query can go beyond retained MEMORY inputs.

    The authenticated owner and selected round still bound the read. Never
    use a surviving price receipt to stand in for a missing private order.
    """
    from agents.analysis_audit_score import parse
    from agents.analysis_committee_archive import recall
    from agents.analysis_submission_memory import _scope
    from agents.analysis_trade_review import review

    if agent != "MEMORY":
        return "개인 모의 기간별 손익은 MEMORY에게 직접 질문하세요."
    unavailable = "이 회차에 연결된 기록으로는 기간 전체를 확인할 수 없습니다. 연구 탭의 7인 제출 결과 비교를 확인하세요."
    if request == ("전체", True):
        unavailable = ("이 회차에는 대조할 수 있는 이전 기록이 부족해 전체 제출 집계를 보류합니다. "
                       "7인 최종 제출 후 다음 확정봉에서 연구 회의를 열어 다시 질문하세요.")
    if request == ("누적실현", True):
        unavailable = "이 회차에 연결된 이전 기록이 부족해 누적 실현 손익을 확인할 수 없습니다. 다음 확정봉에서 연구 회의를 열어 다시 질문하세요."
    if history is None:
        return unavailable
    try:
        period, ledger = request
        seq, events = history.round_seq, history.events
        memory, indexed = _scope(events, seq, data, explicit_ledger=bool(ledger))
        if not memory and (not ledger or not indexed):
            return unavailable
        proof = recall(events[:seq], events[seq-1]["created_ms"], seq)
        prefix = list(indexed.values())
        cutoff = proof["cutoff_ms"]
        if not memory:
            # A legacy frame may predate the MEMORY attachment. An explicit
            # ledger query still needs a real, timely submission in this
            # owner's strictly earlier prefix. Do not infer zero from silence.
            eligible = False
            for event in prefix:
                if event["kind"] != "SUBMIT":
                    continue
                meta = parse(event, indexed)[0]
                if meta["status"] == "INVALID":
                    raise ValueError("RESEARCH_REPLAY_MISMATCH")
                if meta["source"] == "BYBIT" and meta["status"] == "ELIGIBLE":
                    eligible = True
            if not eligible:
                return unavailable
        if ledger and period == "누적실현":
            return _realized(prefix, cutoff)
        if ledger and period == "전체":
            return _overview(prefix, cutoff)
        start, end = _bounds(period, cutoff)
        label = period[:2] + " " + period[2:] if period.startswith("이번") else period
        window = (f'{label} · {_kst(cutoff):%Y-%m-%d %H:%M} KST 마감 전 기록 기준. '
                  f'{start:%Y-%m-%d}부터 {end:%Y-%m-%d %H:%M} KST 전까지 ')
        if ledger == "SELL_FILLS":
            return ("당시 개인 원장 기준 · " + window + "매도 체결 기준 · 부분 매도 포함. "
                    + _fill_report(prefix, cutoff, start, end))
        # The final fill determines the reporting period. The journal write
        # determines when the round can know it. Neither uses the ask time.
        rows = [r for r in review(prefix, cutoff-1)["items"]
                if start <= _kst(r["closed_ms"]) < end]
        retained = {r["seq"]: r["outcome"]["sync_seq"] for r in memory
                    if r["kind"] == "SUBMIT" and "outcome" in r}
        outside = sum(retained.get(r["submission"]) != r["sync_seq"] for r in rows)
        if outside and not ledger:
            return unavailable + " ‘당시 개인 원장 기준’을 질문 앞에 붙이면 같은 마감 전 원장을 대조합니다."
        result = window + "청산 기준. " + _describe(rows)
        if ledger:
            result = "당시 개인 원장 기준 · " + result
            if rows:
                result += " " + _attribution(rows, outside)
        return result
    except (ValueError, TypeError, LookupError, AttributeError, ArithmeticError, OSError):
        raise ValueError("RESEARCH_REPLAY_MISMATCH") from None

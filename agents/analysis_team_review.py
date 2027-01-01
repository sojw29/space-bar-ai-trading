"""Read-only review of one complete, persisted first round.

Opinion hashes identify records in the trusted journal. They cannot authenticate
an externally supplied market feed. Freshness is relative to the original as-of,
never the wall clock when a historical committee is read again.
"""
import re

from agents import analysis_entry_memory as entries, analysis_prints
from agents.analysis_risk_policy import validate_policy
from agents.analysis_team import Agent, _validated, identity, unavailable
from agents.analysis_research_roles import ROLES, ResearchAgent
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS


_HASH = re.compile(r"[0-9a-f]{64}")
_COMMON = ("frame_id", "symbol", "source", "market_status", "close_ms", "asof_ms")
_FINDING = set(unavailable("MISSING"))
_FIELDS = _FINDING | set(_COMMON) | {"agent", "agent_id", "input_ids", "verifiable", "opinion_id"}
_SAMPLE = ("source", "symbol", "provider_ms", "received_ms", "first_ms", "last_ms",
           "count", "volume_btc", "confirm_provider_ms", "confirm_received_ms")


def confirmed_receipt(frame, whale=None):
    """Recheck the saved diagnostic or pre-close receipt, never later availability."""
    inputs = frame["inputs"]
    if "onchain" in inputs or (whale and ("onchain" in whale["input_ids"] or "onchain" in whale["metrics"])):
        from agents.analysis_chain_evidence import check_saved
        check_saved(frame, whale)
    if "trade_gap" in inputs or whale and "trade_gap" in whale["input_ids"]:
        gap = inputs.get("trade_gap")
        if (not whale or "trades" in inputs or frame["source"] != "BYBIT" or frame["symbol"] != "BTCUSDT"
                or frame["status"] != "CURRENT" or not analysis_prints.valid_gap(gap, frame["close_ms"], frame["asof_ms"])
                or whale["input_ids"].get("trade_gap") != identity(gap)):
            raise ValueError("RESEARCH_REPLAY_MISMATCH")
        # check_saved already replayed mixed network and gap observations.
        if whale["status"] != "ERROR" and "onchain" not in inputs:
            from agents.analysis_peer_frame import calculate
            agent = ResearchAgent("WHALE")
            saved = agent.analyze(agent.observe(frame), calculate)
            if saved["status"] != "INSUFFICIENT" or saved["opinion_id"] != whale["opinion_id"]:
                raise ValueError("RESEARCH_REPLAY_MISMATCH")
    page = inputs.get("trades")
    if not isinstance(page, dict) or not page.keys() & {"confirm_provider_ms", "confirm_received_ms"}:
        return None
    if (frame["source"] != "BYBIT" or frame["symbol"] != "BTCUSDT" or frame["status"] != "CURRENT"
            or not inputs.get("bars") or not analysis_prints.valid(page, frame["close_ms"], frame["asof_ms"])
            or not analysis_prints.matches_bar(page, frame["close_ms"], inputs["bars"][-1])):
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    return page


def check_confirmed_prints(frame, rows):
    """Compare the saved statements with the same private page. Never retry failed workers."""
    if frame is None and {"onchain", "trade_gap"}.intersection(rows["WHALE"]["input_ids"]):
        raise ValueError("RESEARCH_REPLAY_MISMATCH")
    page = confirmed_receipt(frame, rows["WHALE"]) if frame is not None else None
    roles = ("WHALE", "FLOW")
    if page is None:
        if any("confirm_provider_ms" in rows[k]["metrics"].get("prints", {}) for k in roles):
            raise ValueError("RESEARCH_REPLAY_MISMATCH")
        return False
    from agents.analysis_peer_frame import calculate
    digest = identity(page)
    for name in roles:
        row = rows[name]
        if row["input_ids"].get("trades") != digest:
            raise ValueError("RESEARCH_REPLAY_MISMATCH")
        if row["status"] != "ERROR":
            agent = ResearchAgent(name)
            saved = agent.analyze(agent.observe(frame), calculate)
            if saved["opinion_id"] != row["opinion_id"]:
                raise ValueError("RESEARCH_REPLAY_MISMATCH")
    return True


def _validated_round(opinions):
    """Finish checking the entire roster before exposing a peer to any agent."""
    if not isinstance(opinions, list) or len(opinions) != len(ROLES):
        raise ValueError("INCOMPLETE_ROSTER")
    rows, shared = {}, {}
    common = sample = None
    for row in opinions:
        if not isinstance(row, dict) or set(row) != _FIELDS:
            raise ValueError("INVALID_OPINION")
        name = row["agent"]
        if type(name) is not str or name not in ROLES or name in rows or row["agent_id"] != ROLES[name].id:
            raise ValueError("INVALID_ROSTER")
        Agent(name).review(row)  # recomputes the opinion ID
        _validated({key: row[key] for key in _FINDING})
        if type(row["close_ms"]) is not int or type(row["asof_ms"]) is not int:
            raise ValueError("INVALID_REVIEW_CLOCK")
        meta = tuple(row[key] for key in _COMMON)
        if common is not None and common != meta:
            raise ValueError("MIXED_FRAME")
        common = meta
        ids = row["input_ids"]
        if not isinstance(ids, dict) or not ids.keys() <= set(ROLES[name].sources):
            raise ValueError("INVALID_INPUT_IDS")
        metrics = row["metrics"]
        if "onchain" in ids or "onchain" in metrics:
            from agents.analysis_chain_evidence import check as check_chain
            check_chain(row)
        if "trade_gap" in ids:
            expected = "PARTIAL" if "onchain" in metrics else "INSUFFICIENT"
            if "trades" in ids or metrics.keys() - {"onchain"} or row["status"] not in (expected, "ERROR"):
                raise ValueError("INCONSISTENT_EVIDENCE")
        if "broad_dollar" in ids or "broad_dollar" in metrics:
            from agents.analysis_dollar_evidence import check as check_dollar
            check_dollar(row)
        if "ecb_policy" in ids or "ecb_policy" in metrics:
            from agents.analysis_policy_evidence import check as check_policy
            check_policy(row)
        if "fx" in ids or "fx" in metrics:
            from agents.analysis_fx_evidence import check as check_fx
            check_fx(row)
        if {"cpi", "empsit"}.intersection(ids) or {"cpi", "empsit"}.intersection(metrics):
            from agents.analysis_bls_evidence import check as check_bls
            check_bls(row)
        if "treasury" in ids or "treasury" in metrics:
            from agents.analysis_yield_curve import check
            check(row)
        if "correlations" in metrics or "paired" in ids:
            from agents.analysis_correlations import valid_opinion
            if not valid_opinion(row):
                raise ValueError("INCONSISTENT_EVIDENCE")
        if "prints" in metrics:
            # Both roles can cite the same sample, with different statistics.
            # A failed worker, a small sample or an older zero-volume baseline
            # can leave one of them without statistics. Never invent the other.
            prints = metrics["prints"]
            if (name not in ("WHALE", "FLOW") or "trades" not in ids
                    or row["status"] != "PARTIAL" or row["family"] != "VOLUME"
                    or row["source"] != "BYBIT" or row["market_status"] != "CURRENT"
                    or not analysis_prints.valid_metrics(name, prints, row["close_ms"], row["asof_ms"])):
                raise ValueError("INCONSISTENT_EVIDENCE")
            observed = {k: prints.get(k) for k in _SAMPLE}
            if sample is not None and sample != observed:
                raise ValueError("INCONSISTENT_EVIDENCE")
            sample = observed
        if name == "FLOW" and any(k in metrics and k not in ids for k in ("perp", "depth", "oi_change")):
            raise ValueError("INCONSISTENT_EVIDENCE")
        # Failed workers retain input IDs, but no comparison or vote.
        if "oi_change" in ids and ("perp" not in ids or row["verifiable"] != ("oi_change" in metrics)):
            raise ValueError("INCONSISTENT_EVIDENCE")
        if "oi_change" in metrics and (
                name != "FLOW" or row["status"] != "PARTIAL" or row["family"] != "VOLUME"
                or row["market_status"] != "CURRENT" or type(metrics["oi_change"]) is not dict
                or type(metrics.get("perp")) is not dict):
            raise ValueError("INCONSISTENT_EVIDENCE")
        for key, digest in ids.items():
            if (type(digest) is not str or not _HASH.fullmatch(digest)
                    or shared.setdefault(key, digest) != digest):
                raise ValueError("INCONSISTENT_EVIDENCE")
        supported = row["status"] in ("OBSERVED", "PARTIAL")
        if row["verifiable"] is not supported or (supported and (not ids or row["family"] == "NONE")):
            raise ValueError("INVALID_SUPPORT")
        rows[name] = row
    # Only the confirmed format guarantees taker metrics independently of
    # the older volume baseline. WHALE's percentile still needs 100 fills.
    if sample and sample["confirm_provider_ms"] is not None:
        for name, minimum in (("FLOW", 1), ("WHALE", 100)):
            row = rows[name]
            if row["status"] != "ERROR" and ("prints" in row["metrics"]) != (sample["count"] >= minimum):
                raise ValueError("INCONSISTENT_EVIDENCE")
    frame_id, symbol, source, state, close, asof = common
    if (type(frame_id) is not str or not _HASH.fullmatch(frame_id) or symbol != "BTCUSDT"
            or state not in ("CURRENT", "DELAYED", "HISTORY")
            or source != ("CSV" if state == "HISTORY" else "BYBIT")
            or close <= 0 or close % INTERVAL_MS or asof < close):
        raise ValueError("INVALID_REVIEW_FRAME")
    for name, row in rows.items():
        if row["input_ids"].keys() != shared.keys() & set(ROLES[name].sources):
            raise ValueError("INCONSISTENT_EVIDENCE")
    return {name: rows[name] for name in ROLES}


def _exchange(rows, speaker, target, issue):
    """Each question and reply refers to the same original target opinion."""
    own, other = rows[speaker], rows[target]
    if not own["verifiable"] or not other["verifiable"]:
        return []
    asker = Agent(speaker)
    if speaker == "DEVIL":
        question = asker.challenge(other)
        # DEVIL counts failures only among breakouts with a known next close.
        challenge = f"{own['evidence'][-1]} {question['objections'][0]}"
    else:
        question = asker.question(other)
        challenge = own["evidence"][0]
    reply = Agent(target).respond(question, other)
    text = f"{target}의 근거 · {question['subject'][0]} {challenge} {issue}"
    first = (target == "NOVA" and "spread_bps" in other["metrics"]
             or target == "WHALE" and "prints" in other["metrics"])
    fact = reply["evidence"][0 if first else -1]
    if target == "FLOW" and "perp" in other["metrics"]:
        # The change, when available, shares the ticker's evidence and
        # counter. Do not include an extra trade sample or add another vote.
        count = 2 if "depth" in other["metrics"] else 1
        answer = " ".join([*reply["evidence"][-count:], *reply["counter"][:count]])
    else:
        answer = f"{reply['summary']} · {fact} {reply['counter'][0]} {reply['invalid_if'][0]}"
    return [
        dict(speaker=speaker, target=target, reference=question["reference"], text=text),
        dict(speaker=target, target=speaker, reference=reply["reference"], text=answer),
    ]


def _entry_exchange(rows):
    """Question the private buy only after the whole roster has published."""
    auditor, memory = rows["AUDITOR"], rows["MEMORY"]
    entry = memory["metrics"].get("entry_last")
    if not entry or not auditor["verifiable"] or not memory["verifiable"]:
        return []
    question = Agent("AUDITOR").question(memory)
    reply = Agent("MEMORY").respond(question, memory)
    fact = entries.describe(entry)
    if fact not in reply["evidence"]:
        raise ValueError("INCONSISTENT_EVIDENCE")
    if entry["status"] in ("OPEN", "PARTIAL", "SETTLE_FIRST"):
        issue = "어디까지 체결됐고 정산을 더 확인해야 할 수량은 얼마입니까?"
        limit = "아직 확정되지 않은 잔량은 이후 모의 원장 동기화에서 확인해야 합니다."
    elif entry["remaining"]:
        issue = "왜 전량 체결되지 않았습니까? 체결분과 남은 수량을 구분해 주세요."
        limit = "미체결 잔량은 매수 비용과 손익 계산에서 제외합니다."
    else:
        issue = "실제 모의 체결 수량과 매수 수수료를 확인해 주세요."
        limit = "매수 수수료만으로 전량 청산 손익을 판단할 수 없습니다."
    text = (f'관측 원장 기준으로 {auditor["evidence"][0]} '
            f'개인 모의 매수 #{entry["seq"]}의 기록은 별도로 대조해야 합니다. {issue}')
    return [dict(speaker="AUDITOR", target="MEMORY", reference=question["reference"], text=text),
            dict(speaker="MEMORY", target="AUDITOR", reference=reply["reference"], text=f"{fact} {limit}")]


def _news_exchange(rows):
    """Challenge coverage, not the truth of an external headline or a trading signal."""
    pulse = rows["PULSE"]
    if (not rows["DEVIL"]["verifiable"] or not pulse["verifiable"]
            or "rss" not in pulse["input_ids"] or pulse["metrics"].get("rss_status") not in ("OK", "PARTIAL")):
        return []
    question = Agent("DEVIL").challenge(pulse)
    reply = Agent("PULSE").respond(question, pulse)
    counts = reply["metrics"]
    coverage = " · ".join(reply["missing"]) or "수집 대상 매체의 응답 정상"
    issue = (f'{counts["source_count"]}개 매체의 제목 {counts["article_count"]}건을 '
             f'각각 독립적인 사건으로 볼 수 있습니까? {question["objections"][0]}')
    answer = (f'{coverage}. {reply["evidence"][-1]} 60분 내 같은 제목의 중복 후보는 '
              f'{counts["potentially_repeated_articles"]}건입니다. {counts["cluster_count"]}개 묶음 중 '
              f'BTC 언급 {counts["btc_mentions"]}건, 보안 언급 {counts["security_mentions"]}건을 확인했습니다. '
              f'{reply["uncertainty"]}')
    return [dict(speaker="DEVIL", target="PULSE", reference=question["reference"], text=issue),
            dict(speaker="PULSE", target="DEVIL", reference=reply["reference"], text=answer)]


def _decision(rows, votes, conflicts):
    risk, executor = rows["SHIELD"], rows["EXECUTOR"]
    if risk["status"] == "ERROR":
        return "HALTED", f"SHIELD 계산이 실패해 신규 모의 진입을 중지합니다. {risk['summary']}"
    # Historical rounds have no override metadata. For a configured owner,
    # both independent checks must use exactly the same effective limits.
    checks = risk["metrics"]
    other = executor["metrics"]
    keys = {"policy_version", "policy_effective_ms", "policy_halted", "limits"}
    if keys.intersection(checks) or keys.intersection(other):
        try:
            for metrics in (checks, other):
                validate_policy(dict(version=metrics["policy_version"], effective_ms=metrics["policy_effective_ms"],
                                     halted=metrics["policy_halted"], limits=metrics["limits"]))
            if checks["policy_effective_ms"] > risk["asof_ms"] or any(checks[k] != other[k] for k in keys):
                raise ValueError("POLICY_MISMATCH")
        except (KeyError, ValueError):
            return "HALTED", "SHIELD와 EXECUTOR가 적용한 위험 설정과 적용 시각을 검증할 수 없습니다."
        if checks["policy_halted"]:
            return "HALTED", "관리자 긴급 정지로 신규 모의 진입을 중지합니다. 보유분의 보호 청산은 유지합니다."
    if risk["market_status"] != "CURRENT" or risk["asof_ms"] >= risk["close_ms"] + INTERVAL_MS:
        return "INSUFFICIENT", "현재 기준 시각과 일치하는 확정봉과 위험 자료가 필요합니다."
    if (risk["status"] != "OBSERVED" or risk["missing"] or risk["family"] != "RISK"
            or set(risk["input_ids"]) != {"bars", "ledger", "risk"}):
        return "INSUFFICIENT", f"SHIELD의 필수 근거를 확인할 수 없습니다. {risk['summary']}"
    reasons = checks.get("reasons")
    if (type(checks.get("veto")) is not bool or not isinstance(reasons, list)
            or checks["veto"] != bool(reasons)):
        return "HALTED", "SHIELD의 거부권과 위험 사유가 일치하지 않아 검토를 중지합니다."
    if checks["veto"]:
        stop = "DAILY_STOP" in reasons or "DRAWDOWN_HALT" in reasons or "ADMIN_STOP" in reasons
        return ("HALTED" if stop else "RISK_LIMIT"), f"SHIELD 거부권 적용 · {risk['summary']}"
    if executor["status"] == "ERROR":
        return "HALTED", "모의 체결 비용 검증이 실패했습니다."
    if executor["status"] != "OBSERVED" or executor["missing"]:
        return "INSUFFICIENT", "같은 시각의 모의 잔고와 비용 검증이 필요합니다."
    if executor["metrics"].get("entry_blocked") is not False or executor["metrics"].get("reasons") != []:
        return "HALTED", "SHIELD와 EXECUTOR의 모의 진입 검토가 일치하지 않습니다."
    unavailable_roles = [name for name in ("CHART", "ATLAS", "DEVIL") if not rows[name]["verifiable"]]
    if unavailable_roles:
        return "INSUFFICIENT", f"{', '.join(unavailable_roles)}의 검토 근거를 확인할 수 없습니다."
    if conflicts:
        return "MORE_ANALYSIS", "상승과 하락 의견이 충돌합니다. 표 수로 결정하지 않고 상반된 근거를 재검토합니다."
    if any(v != "WAIT" for v in votes.values()):
        return "MORE_ANALYSIS", "방향 의견이 있습니다. 같은 가격에서 나온 근거를 묶고 독립 검증과 비용 차감 결과를 요청합니다."
    return "WAIT", "검증 가능한 방향 의견이 없어 다음 확정봉까지 관망합니다."


def review(opinions):
    """Summarize, never execute. Missing optional feeds remain explicit abstentions."""
    rows = _validated_round(opinions)
    votes, families, missing = {}, {}, {}
    for name, row in rows.items():
        votes[name] = Agent(name).vote(row)
        if row["verifiable"]:
            families.setdefault(row["family"], []).append(name)
        if row["missing"]:
            missing[name] = list(row["missing"])
    sides = {direction: [name for name, vote in votes.items() if vote == direction]
             for direction in ("LONG", "SHORT")}
    conflicts = sides if all(sides.values()) else {}
    decision, reason = _decision(rows, votes, conflicts)
    exchanges = []
    flow = rows["FLOW"]["metrics"]
    if "perp" in flow:
        observed = "호가와 " if "depth" in flow else ""
        if "oi_change" in flow:
            flow_question = (f"{observed}펀딩비율·미결제약정을 확인한 시각과 직전 관측 대비 "
                             "미결제약정 증감은 얼마이며, 수급 판단의 한계는 무엇입니까?")
        else:
            flow_question = f"{observed}펀딩비율·미결제약정을 확인한 시각과 수급 판단의 한계는 무엇입니까?"
    elif "depth" in flow:
        flow_question = "5단계 호가 잔량과 실제 체결을 구분해 수급 방향을 판단할 수 있습니까?"
    else:
        flow_question = "거래량만으로 수급 방향까지 확인할 수 있습니까?"
    for speaker, target, issue in (
        ("DEVIL", "CHART", "이 관측에서 추세와 돌파 판단이 무효가 되는 조건은 무엇입니까?"),
        ("ATLAS", "FLOW", flow_question),
        ("ATLAS", "SHIELD", "위험 한도에 따른 거부 사유와 재검토 조건은 무엇입니까?"),
    ):
        exchanges.extend(_exchange(rows, speaker, target, issue))
    if "universe" in rows["HUNTER"]["metrics"]:
        exchanges.extend(_exchange(rows, "ATLAS", "HUNTER",
                                   "같은 시각의 종목별 상대 강도와 후보에서 제외할 조건을 확인해 주세요."))
    if "spread_bps" in rows["NOVA"]["metrics"]:
        exchanges.extend(_exchange(rows, "ATLAS", "NOVA",
                                   "두 금리의 적용일과 수신 시각, 차이를 해석할 때의 한계는 무엇입니까?"))
    if "broad_dollar" in rows["NOVA"]["metrics"]:
        from agents.analysis_dollar_evidence import exchange as dollar_exchange
        exchanges.extend(dollar_exchange(rows))
    if "ecb_policy" in rows["NOVA"]["metrics"]:
        from agents.analysis_policy_evidence import exchange as policy_exchange
        exchanges.extend(policy_exchange(rows))
    if "fx" in rows["NOVA"]["metrics"]:
        from agents.analysis_fx_evidence import exchange as fx_exchange
        exchanges.extend(fx_exchange(rows))
    if {"cpi", "empsit"}.intersection(rows["NOVA"]["metrics"]):
        from agents.analysis_bls_evidence import exchange as release_exchange
        exchanges.extend(release_exchange(rows))
    if "treasury" in rows["NOVA"]["metrics"]:
        from agents.analysis_yield_curve import exchange
        exchanges.extend(exchange(rows))
    if "prints" in rows["WHALE"]["metrics"]:
        exchanges.extend(_exchange(rows, "FLOW", "WHALE",
                                   "이 표본의 큰 체결을 특정 투자자의 매매나 자금 이동으로 볼 수 있습니까?"))
    if "onchain" in rows["WHALE"]["metrics"]:
        from agents.analysis_chain_evidence import exchange as block_exchange
        exchanges.extend(block_exchange(rows))
    exchanges.extend(_news_exchange(rows))
    exchanges.extend(_entry_exchange(rows))
    conditions = [condition for name in ("SHIELD", "CHART", "DEVIL", "STRATEGY")
                  for condition in rows[name]["invalid_if"]]
    if decision in ("INSUFFICIENT", "HALTED"):
        conditions.append("현재 확정봉, 모의 원장과 위험 검증이 모두 확인되면 다시 검토합니다.")
    risk = rows["SHIELD"]
    return dict(frame_id=risk["frame_id"], decision=decision, reason=reason,
                invalid_if=list(dict.fromkeys(conditions)), votes=votes, families=families,
                exchanges=exchanges, missing=missing, conflicts=conflicts,
                shield_veto=risk["metrics"].get("veto") is not False or risk["status"] != "OBSERVED",
                paper_only=True, orders_enabled=False, entry_blocked=True, used_for_book=False)

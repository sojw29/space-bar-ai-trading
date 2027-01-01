"""Project only the inputs of a saved, validated private committee.

An input is what an analyst received. Its presence is not proof that the
analyst could use it, or that a provider is available at display time.
"""
from agents import analysis_peers, analysis_research_news, analysis_sources
from agents.analysis_audit_score import _round
from agents.analysis_team import _ms
from agents.analysis_team_context import _coverage
from agents.analysis_team_review import check_confirmed_prints


def _item(count, label, status="READY"):
    return dict(count=count, label=label, status=status if count or status == "UNAVAILABLE" else "EMPTY")


def _headlines(key, frame):
    rss = frame["inputs"].get("rss")
    if rss is None:
        news = _coverage(frame)
        n = news["total"] if news else 0
        return _item(n, f"기사 {n}건 · 수신 상태 미기록", "PARTIAL")
    if not analysis_research_news.valid(frame):
        return _item(0, "RSS 자료 검증 실패", "UNAVAILABLE")
    status = rss["status"]
    if status == "PENDING":
        return (_item(0, "RSS 수신 대기", "UNAVAILABLE") if key == "rss"
                else _item(0, "분석에 전달된 기사 0건"))
    if status in ("EMPTY", "DELAYED", "UNAVAILABLE"):
        reason = {"EMPTY": "유효 기사 없음", "DELAYED": "수신 지연", "UNAVAILABLE": "수신 실패"}[status]
        return _item(0, "RSS " + reason, "EMPTY" if status == "EMPTY" else "UNAVAILABLE")
    health = "READY" if status == "OK" else "PARTIAL"
    if key == "rss":
        sources = rss["sources"]
        n = sum(s in ("OK", "PARTIAL") for s in sources.values())
        return _item(n, f"RSS {n}/{len(sources)}개 출처 수신 · 채택 {sum(rss['accepted'].values())}건", health)
    general, extra = rss["general_count"], rss["topic_count"]
    return _item(general + extra, f"일반 기사 {general}건 · 추가 주제 기사 {extra}건", health)


def _describe(key, frame):
    inputs, close, asof = frame["inputs"], frame["close_ms"], frame["asof_ms"]
    value = inputs[key]
    if key == "bars":
        label = "Bybit" if frame["source"] == "BYBIT" else "과거 CSV"
        return _item(len(value), f"{label} BTCUSDT · 5분 확정봉 {len(value)}개")
    if key in ("news", "rss"):
        return _headlines(key, frame)
    if key == "onchain":
        from agents.analysis_chain_evidence import label
        if not analysis_sources.accepted(key, value, close, asof, inputs["bars"][-1]):
            return _item(0, "비트코인 블록 집계 검증 실패", "UNAVAILABLE")
        return _item(len(value["blocks"]), label(value))
    if key == "broad_dollar":
        from agents.analysis_dollar_evidence import label as dollar_label
        if not analysis_sources.accepted(key, value, close, asof, inputs["bars"][-1]):
            return _item(0, "광의 달러지수 검증 실패", "UNAVAILABLE")
        return _item(2, dollar_label(value))
    if key == "ecb_policy":
        from agents.analysis_policy_evidence import label as policy_label
        if not analysis_sources.accepted(key, value, close, asof, inputs["bars"][-1]):
            return _item(0, "유럽중앙은행 정책금리 검증 실패", "UNAVAILABLE")
        return _item(2, policy_label(value))
    if key == "fx":
        from agents.analysis_fx_evidence import label as fx_label
        if not analysis_sources.accepted(key, value, close, asof, inputs["bars"][-1]):
            return _item(0, "유럽중앙은행 기준환율 검증 실패", "UNAVAILABLE")
        return _item(2, fx_label(value))
    if key in ("cpi", "empsit"):
        if not analysis_sources.accepted(key, value, close, asof, inputs["bars"][-1]):
            return _item(0, "미국 노동통계국 발표 검증 실패", "UNAVAILABLE")
        label = "CPI-U" if key == "cpi" else "고용"
        count = 3 if "previous_monthly_sa_pct" in value else 2
        return _item(count, f"미국 노동통계국 · {label} · 기준월 {value['period']}")
    if key == "treasury":
        if not analysis_sources.accepted(key, value, close, asof, inputs["bars"][-1]):
            return _item(0, "미국 국채 수익률 검증 실패", "UNAVAILABLE")
        return _item(2, f"미국 재무부 · 2년물·10년물 · 기준일 {value['date']}")
    if key == "oi_change":
        return _item(1, f"Bybit BTCUSDT · 직전 봉 분석 #{value['previous_seq']}의 미결제약정")
    if key == "perp":
        if not analysis_sources.accepted(key, value, close, asof, inputs["bars"][-1]):
            return _item(0, "펀딩·미결제약정 자료 검증 실패", "UNAVAILABLE")
        return _item(1, "Bybit BTCUSDT · 펀딩비율과 미결제약정")
    if key == "depth":
        if not analysis_sources.accepted(key, value, close, asof, inputs["bars"][-1]):
            return _item(0, "호가 자료 검증 실패", "UNAVAILABLE")
        return _item(5, "Bybit BTCUSDT · 매수·매도 각 5단계 호가")
    if key == "trade_gap":
        from agents.analysis_prints import gap_label
        return _item(0, gap_label(value, close), "UNAVAILABLE")
    if key in ("macro", "trades"):
        if key == "macro":
            from agents.analysis_rates import gap_label, valid_gap
            if valid_gap(value, close, asof):
                return _item(0, gap_label(value), "UNAVAILABLE")
        if not analysis_sources.accepted(key, value, close, asof, inputs["bars"][-1]):
            return _item(0, "금리 자료 검증 실패" if key == "macro" else "체결 표본 검증 실패", "UNAVAILABLE")
        if key == "macro":
            return _item(2, f"뉴욕 연은 EFFR·SOFR · 적용일 {value['effective_date']}")
        n = len(value["rows"])
        bounds = (f"{value['min_price']}~{value['max_price']} USDT"
                  if "min_price" in value else "체결가 미기록")
        timing = " · 마감 전 수신 · 마감 후 대조" if "confirm_provider_ms" in value else ""
        return _item(n, f"Bybit 일반 체결 표본 {n}건 · {bounds}{timing}", "PARTIAL")
    if key == "flow":
        if not analysis_peers.valid(value, "OKX", "BTCUSDT", close, asof):
            return _item(0, "OKX 비교 자료 검증 실패", "UNAVAILABLE")
        return _item(len(value["bars"]), f"OKX BTCUSDT · 5분 확정봉 {len(value['bars'])}개")
    if key == "universe":
        names = [s for s in ("ETHUSDT", "SOLUSDT") if analysis_peers.valid(value.get(s), "BYBIT", s, close, asof)]
        if not names:
            return _item(0, "비교 종목 검증 실패", "UNAVAILABLE")
        return _item(len(names), "Bybit 비교 종목 · " + ", ".join(names),
                     "READY" if len(names) == 2 else "PARTIAL")
    if key == "paired":
        # _round has rechecked every series against its original peer receipt.
        return _item(len(value), "Bybit BTCUSDT와 동시점 종가 21개 · " + ", ".join(sorted(value)),
                     "READY" if len(value) == 2 else "PARTIAL")
    if key == "ledger":
        return _item(1, "Bybit 관찰용 모의 원장")
    if key == "risk":
        return _item(1, "관찰용 모의 원장의 위험 한도")
    if key == "outcomes":
        return _item(len(value), f"관찰용 예측 평가 · 분석가 {len(value)}명")
    if key == "memory":
        return _item(len(value), f"기준 시각까지의 개인 기록 {len(value)}건")
    return _item(0, "확인할 수 없는 입력", "UNAVAILABLE")


def project(events, team):
    """Keep supplementary display failures isolated from risk controls and all writes."""
    try:
        seq = team["seq"]
        if type(seq) is not int or not 1 <= seq <= len(events):
            return {}
        event = next(e for e in reversed(events) if e["kind"] in ("RESEARCH", "REVISE"))
        if event is not events[seq-1] or event["seq"] != seq:
            return {}
        data = event["data"]
        frame = data["frame"]
        asof = _ms(data["asof"])
        if (type(event["created_ms"]) is not int or event["created_ms"] < asof
                or any(data[k] != team[k] for k in ("asof", "source", "close_ms"))):
            return {}
        _, rows = _round(data, asof, frame["status"])
        confirmed = check_confirmed_prints(frame, rows)
        if "oi_change" in frame["inputs"]:
            from agents.analysis_peer_frame import prior_perp, reproduces_flow
            previous = prior_perp(frame, events[:seq-1])
            flow = rows["FLOW"]
            if (previous is None or previous != frame["inputs"]["oi_change"]
                    or "perp" not in frame["inputs"]
                    or flow["verifiable"] and not confirmed and not reproduces_flow(frame, flow)):
                return {}
        refs = {}
        for row, visible in zip(rows.values(), team["opinions"], strict=True):
            if any(visible[k] != v for k, v in row.items()):
                return {}
            refs.update(row["input_ids"])
        items = {k: dict(id=digest, **_describe(k, frame)) for k, digest in refs.items()}
        return {"evidence": dict(round_seq=seq, asof_ms=asof, frame_id=frame["id"], inputs=items)}
    except (ValueError, TypeError, LookupError, AttributeError, ArithmeticError, OSError, StopIteration):
        return {}

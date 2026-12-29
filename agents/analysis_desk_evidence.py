"""Read-only evidence for the original six V26 ballots and COMMANDER.

A single desk reads only closed bars. A full round must also agree with the
published V26 contract and the paper room's separate review, without running
a book, fitting a model or using the optional daily panel as extra votes.
"""
from math import isfinite, sqrt

from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, validate_candles
from agents.multi_agent_v26 import AGENTS
from agents.paper_room import LOOKBACK, meeting
from agents.paper_room_minutes import verify_rule_meeting
from agents.paper_room_rule_evidence import verify_rule_evidence


NAMES = (*AGENTS, "COMMANDER")
_TASKS = {
    "ATLAS": "이동평균 추세 분석",
    "ORBIT": "거래량과 봉 방향 확인",
    "ECHO": "이전 가격대 돌파 확인",
    "PULSE": "단기 모멘텀 측정",
    "QUANT": "수익률 표본과 검증 한계 점검",
    "APEX": "변동성 거부 조건 검사",
    "COMMANDER": "의견 집계와 위험 조건 검토",
}
_SIDE = {"LONG": "상승", "SHORT": "하락", "WAIT": "관망"}


def _row(name, decision, metrics, result, evidence, counter, risk, invalid_if, status="COMPLETE"):
    if any(type(v) is not str and not isfinite(v) for v in metrics.values()):
        raise ArithmeticError("NONFINITE_DESK_RESULT")
    return dict(agent=name, task=_TASKS[name], decision=decision, status=status, metrics=metrics,
                result=result, evidence=evidence, counter=counter, risk=risk, invalid_if=invalid_if)


def _blocked(name, count, error=False):
    return _row(name, "WAIT", {"확인한 봉 수": count},
                "계산 오류로 판단 보류" if error else "완성된 봉 부족으로 판단 보류",
                f"마감된 5분봉 {count}개를 받았습니다.",
                "계산에 실패한 결과는 근거로 쓸 수 없습니다." if error else
                f"기존 분석 규칙에는 연속된 봉 {LOOKBACK}개가 필요합니다.",
                "누락된 판단을 찬성표로 대체할 수 없습니다.",
                "입력 자료를 다시 검증한 뒤 재계산합니다.",
                status="ERROR" if error else "INSUFFICIENT")


def _atlas(bars):
    closes = [float(b["close"]) for b in bars[-50:]]
    close = closes[-1]
    fast, slow = sum(closes[-20:]) / 20, sum(closes) / 50
    side = "LONG" if close > fast > slow else "SHORT" if close < fast < slow else "WAIT"
    gap = 100 * (close / fast - 1)
    return _row("ATLAS", side, {"종가": close, "20봉 이동평균": fast, "50봉 이동평균": slow,
                                "20봉선과의 차이(%)": gap},
                f"이동평균 추세 판단은 {_SIDE[side]}입니다.",
                f"종가 {close:.9g}, 20봉 평균 {fast:.9g}, 50봉 평균 {slow:.9g}입니다.",
                f"종가가 20봉선과 {gap:+.5g}% 차이 나도 가격만으로 거래량은 확인할 수 없습니다.",
                "이동평균은 급격한 추세 변화에 늦게 반응합니다.",
                "종가와 두 평균의 배열이 달라지면 추세 판단을 재검토합니다.")


def _orbit(bars):
    current = bars[-1]
    average = sum(float(b["volume"]) for b in bars[-21:-1]) / 20
    volume, opening, close = (float(current[k]) for k in ("volume", "open", "close"))
    metrics = {"거래량": volume, "직전 20봉 평균 거래량": average, "시가": opening, "종가": close}
    if not average:
        return _row("ORBIT", "WAIT", metrics, "비교할 거래량이 없어 판단을 보류합니다.",
                    f"현재 거래량은 {volume:.9g}, 직전 20봉 평균은 0입니다.",
                    "분모가 0이라 거래량 배수를 계산할 수 없습니다.",
                    "상승 확인 근거로 쓸 수 없습니다.",
                    "직전 20봉의 평균 거래량이 양수일 때 다시 비교합니다.", "INSUFFICIENT")
    ratio = volume / average
    metrics["거래량 배수"] = ratio
    side = "WAIT"
    if volume < average * 1.3:
        result = "거래량이 평균의 1.3배에 미치지 않아 관망합니다."
    elif close == opening:
        result = "거래량은 늘었지만 시가와 종가가 같아 관망합니다."
    else:
        side = "LONG" if close > opening else "SHORT"
        result = f"거래량 증가와 봉 방향이 {_SIDE[side]} 조건을 충족합니다."
    return _row("ORBIT", side, metrics, result,
                f"거래량 {volume:.9g}은 직전 20봉 평균 {average:.9g}의 {ratio:.9g}배입니다. 기준은 1.3배입니다.",
                f"시가 {opening:.9g}와 종가 {close:.9g}만으로 매수·매도 체결량을 분리할 수 없습니다.",
                "거래량 증가가 특정 투자자의 매수를 뜻하지 않습니다.",
                "거래량 배수가 1.3을 넘나들거나 시가 대비 종가 방향이 바뀌면 다시 확인합니다.")


def _echo(bars):
    prior = bars[-21:-1]
    high, low = max(b["high"] for b in prior), min(b["low"] for b in prior)
    close = bars[-1]["close"]
    side = "LONG" if close > high else "SHORT" if close < low else "WAIT"
    result = {"LONG": "이전 고점을 상향 돌파했습니다.", "SHORT": "이전 저점을 하향 이탈했습니다.",
              "WAIT": "종가가 이전 범위 안에 있습니다."}
    return _row("ECHO", side, {"직전 20봉 고점": high, "직전 20봉 저점": low, "종가": close},
                result[side], f"직전 20봉의 저점은 {low:.9g}, 고점은 {high:.9g}, 현재 종가는 {close:.9g}입니다.",
                f"종가와 이전 고점의 차이는 {close-high:+.8g}, 저점과의 차이는 {close-low:+.8g}입니다. "
                "경계와 같은 값은 돌파로 세지 않습니다.",
                "한 번의 돌파가 다음 봉까지 이어진다는 보장은 없습니다.",
                "종가가 이전 가격대의 경계를 다시 통과하면 판단을 갱신합니다.")


def _pulse(bars):
    close, base = float(bars[-1]["close"]), float(bars[-6]["close"])
    change = close / base - 1
    latest = close / bars[-2]["close"] - 1
    side = "LONG" if change > .003 else "SHORT" if change < -.003 else "WAIT"
    return _row("PULSE", side, {"5봉 전 종가": base, "종가": close, "5봉 수익률(%)": 100 * change,
                                "1봉 수익률(%)": 100 * latest},
                f"25분 모멘텀 판단은 {_SIDE[side]}입니다.",
                f"5봉 전 {base:.9g}에서 {close:.9g}로 {100*change:+.9g}% 변했습니다. 기준은 ±0.3%입니다.",
                f"마지막 5분 수익률은 {100*latest:+.6g}%입니다. 측정 기간에 따라 방향이 달라질 수 있습니다.",
                "가격 모멘텀과 추세가 같은 종가에 의존합니다.",
                "다음 봉 마감 때 최근 5봉 수익률이 ±0.3% 경계를 통과하면 재검토합니다.")


def _returns(bars):
    prices = [float(b["close"]) for b in bars]
    return [b / a - 1 for a, b in zip(prices, prices[1:])]


def _quant(bars):
    moves = _returns(bars)
    up, down = sum(x > 0 for x in moves), sum(x < 0 for x in moves)
    mean = 100 * sum(moves) / len(moves)
    return _row("QUANT", "WAIT", {"표본 수": len(moves), "상승 구간": up, "하락 구간": down,
                                  "평균 수익률(%)": mean, "최저 수익률(%)": 100 * min(moves)},
                "독립 검증된 방향 모델이 없어 기권합니다.",
                f"5분 수익률 {len(moves)}개 중 상승 {up}개, 하락 {down}개이며 평균은 {mean:+.6g}%입니다.",
                f"가장 낮았던 수익률은 {100*min(moves):+.6g}%입니다. 상승 횟수만으로 예측 실력을 평가할 수 없습니다.",
                "연속된 가격 표본이며 전략별 진입 시점과 거래 비용을 반영하지 않았습니다.",
                "별도 기간의 검증 결과와 비용 근거가 확보되면 기권 사유를 재검토합니다.", "ABSTAIN")


def _apex(bars):
    moves = _returns(bars[-21:])
    rms = sqrt(sum(x * x for x in moves) / 20)
    veto = rms > .02
    worst = 100 * max(abs(x) for x in moves)
    return _row("APEX", "WAIT", {"20봉 변동성(%)": 100 * rms, "거부 기준(%)": 2,
                                 "최대 절대 변동(%)": worst, "거부권": "발동" if veto else "미발동"},
                "변동성 한도 초과로 거부합니다." if veto else "변동성 거부 조건에 해당하지 않습니다.",
                f"최근 20개 5분 수익률의 변동성(RMS)은 {100*rms:.10g}%입니다. 2%를 초과하면 거부합니다.",
                f"한 봉의 최대 절대 변동은 {worst:.8g}%입니다. 전체 평균과 개별 급등락은 다릅니다.",
                "거부 시 방향 합의보다 우선합니다. 한도 이내여도 거래 승인은 아닙니다.",
                "반올림 전 변동성이 2% 경계를 통과하면 거부 여부를 재검토합니다.")


_ANALYSTS = dict(ATLAS=_atlas, ORBIT=_orbit, ECHO=_echo, PULSE=_pulse, QUANT=_quant, APEX=_apex)


def _independent(name, bars):
    if len(bars) < LOOKBACK:
        return _blocked(name, len(bars))
    try:
        return _ANALYSTS[name](bars)
    except (ArithmeticError, ValueError, RuntimeError):
        return _blocked(name, len(bars), error=True)


def _commander(review, rows):
    commander = review["analysis"]["commander"]
    up, down = commander["long_votes"], commander["short_votes"]
    verdict = review["verdict"]
    reason = {
        "CONSENSUS": "의견 정족수와 검토 조건을 충족했습니다.",
        "NO_CONSENSUS": "같은 방향 3표 이상, 반대 0표 조건을 충족하지 못했습니다.",
        "VOLUME_UNCONFIRMED": "상승 의견이 모였지만 ORBIT의 거래량 확인이 없습니다.",
        "VOLATILITY_VETO": "APEX가 변동성 한도 초과로 거부했습니다.",
    }[review["review"]]
    return _row("COMMANDER", verdict, {"상승표": up, "하락표": down, "무방향표": len(AGENTS)-up-down,
                                       "검토 전 의견": _SIDE[commander["decision"]],
                                       "거부권": rows["APEX"]["metrics"]["거부권"]},
                f"최종 연구 판단은 {_SIDE[verdict]}입니다. {reason}",
                f"상승 {up}표, 하락 {down}표, 무방향 {len(AGENTS)-up-down}표입니다. "
                f"검토 전 의견은 {_SIDE[commander['decision']]}입니다.",
                f"가격에 의존하는 추세·돌파·모멘텀은 서로 연관됩니다. {rows['ORBIT']['evidence']}",
                f"{rows['APEX']['result']} 연구 판단은 주문 지시가 아닙니다.",
                "방향별 정족수, 상승 시 거래량 확인 또는 변동성 거부 여부가 달라지면 재검토합니다.")


def _window(market):
    bars = market["bars"]
    if not isinstance(bars, list) or len(bars) > 200:
        raise ValueError("INVALID_DESK_WINDOW")
    if bars:
        validate_candles(bars, min_bars=1)
        if type(market.get("close_ms")) is not int or market["close_ms"] != bars[-1]["timestamp_ms"] + INTERVAL_MS:
            raise ValueError("INVALID_DESK_CLOSE")
    return bars[-LOOKBACK:]


def _round(bars, review=None):
    rows = {name: _independent(name, bars) for name in AGENTS}
    if len(bars) < LOOKBACK or any(row["status"] == "ERROR" for row in rows.values()):
        rows["COMMANDER"] = _blocked("COMMANDER", len(bars), error=len(bars) >= LOOKBACK)
        return rows
    if review is None:
        # V26 takes opening timestamps in seconds. Keep the original closed
        # bars in milliseconds for the independent evidence verifier.
        review = meeting([dict(bar, timestamp=bar["timestamp_ms"] // 1000) for bar in bars])
    verify_rule_evidence(review["analysis"], bars)
    verify_rule_meeting(review)
    for ballot in review["analysis"]["agents"]:
        if rows[ballot["agent"]]["decision"] != ballot["decision"]:
            raise ValueError("DESK_BALLOT_MISMATCH")
    if (rows["APEX"]["metrics"]["거부권"] == "발동") != review["analysis"]["commander"]["risk_veto"]:
        raise ValueError("DESK_VETO_MISMATCH")
    rows["COMMANDER"] = _commander(review, rows)
    return rows


def inspect_market(market):
    """Audit the server's rule meeting. Advisory models are separate observations."""
    if not isinstance(market.get("meeting"), dict):
        raise ValueError("MISSING_DESK_MEETING")
    return _round(_window(market), market["meeting"])


def run(market, name):
    """Recalculate one ballot from its own data, or conduct a new V26 review."""
    if name not in (*NAMES, "ALL"):
        raise ValueError("UNKNOWN_DESK")
    bars = _window(market)
    if name in AGENTS:
        return _independent(name, bars)
    rows = _round(bars)
    return rows if name == "ALL" else rows["COMMANDER"]


def discussion(rows):
    """Present independent evidence before challenges and the chair's conclusion."""
    if set(rows) != set(NAMES) or any(row["agent"] != name for name, row in rows.items()):
        raise ValueError("INVALID_DESK_ROSTER")
    lines = []

    def say(agent, text, target=None):
        lines.append(dict(agent=agent, text=text, target=target))

    for name in AGENTS:
        row = rows[name]
        say(name, f"{row['result']} {row['evidence']}")
    if rows["COMMANDER"]["status"] == "COMPLETE":
        # Test price signals against the other specialist's own observations.
        for asker, respondent, issue in (
            ("ATLAS", "ORBIT", "거래량과 봉 방향"),
            ("PULSE", "ECHO", "직전 20봉의 가격 범위"),
        ):
            a, b = rows[asker], rows[respondent]
            left, right = a["decision"], b["decision"]
            say(asker, f"{a['evidence']} {issue} 기준으로도 {_SIDE[left]} 판단이 타당합니까?", respondent)
            if right == "WAIT":
                answer = f"{asker}의 {_SIDE[left]} 판단과 별개로 제 기준에서는 방향을 확인할 수 없습니다."
            elif left == right:
                answer = f"{asker}와 방향은 같지만 {_SIDE[left]}을 독립적으로 입증하지는 못합니다."
            else:
                answer = f"{asker}의 {_SIDE[left]} 의견과 달리 제 관측은 {_SIDE[right]}입니다."
            say(respondent, f"{answer} {b['evidence']} {b['counter']}", asker)
        say("QUANT", f"{rows['QUANT']['counter']} 최근 20개 수익률은 변동성 한도를 넘습니까?", "APEX")
        risk = rows["APEX"]
        say("APEX", f"{risk['result']} {risk['evidence']} {risk['counter']}", "QUANT")
    chair = rows["COMMANDER"]
    say("COMMANDER", f"{chair['evidence']} {chair['result']} {chair['risk']}")
    return lines

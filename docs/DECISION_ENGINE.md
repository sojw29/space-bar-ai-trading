# 판단 근거와 의사결정 권한

## 현재 7인 데스크의 판단 규칙

[7인 회의](MEETING_ENGINE.md)는 BTCUSDT의 마감된 5분봉 55개를 사용한다. [개별 계산](../agents/analysis_desk_evidence.py)은 여섯 담당자에게 같은 봉을 전달하고, [기존 V26](../agents/multi_agent_v26.py)의 표와 [모의 연구실](../agents/paper_room.py)의 후속 검토를 대조한다. COMMANDER는 여섯 의견을 집계하며 추가 방향표를 행사하지 않는다.

| 담당자 | 계산과 판정 |
|---|---|
| ATLAS | 현재 종가를 포함해 20봉과 50봉 단순이동평균을 계산한다. 종가 > 20봉선 > 50봉선이면 상승, 반대의 엄격한 순서면 하락, 나머지는 관망한다. |
| ORBIT | 현재 봉을 뺀 직전 20봉 평균 거래량의 1.3배 이상일 때 종가가 시가보다 높으면 상승, 낮으면 하락이다. 시가와 종가가 같으면 관망한다. 분모가 0이면 배수를 만들지 않고 자료 부족으로 처리한다. |
| ECHO | 직전 20봉의 최고가 위로 종가가 올라가면 상승, 최저가 아래로 내려가면 하락이다. 경계와 같으면 관망한다. |
| PULSE | 현재 종가를 5봉 전 종가로 나눈 값에서 1을 뺀다. +0.3% 초과는 상승, −0.3% 미만은 하락이다. 1봉 수익률도 함께 표시해 기간 차이를 비교한다. |
| QUANT | 55개 종가에서 인접한 54개 수익률의 상승·하락 횟수, 평균, 최솟값을 구한다. 검증된 독립 예측 모델이 없어 기권한다. |
| APEX | 최근 20개 5분 수익률의 제곱 평균에 제곱근을 취한다. 반올림 전 값이 2%를 초과하면 거부한다. 방향표는 항상 관망이며 거부권은 별도로 기록한다. |
| COMMANDER | APEX가 거부하면 `VOLATILITY_VETO`로 관망한다. 같은 방향 3표 이상이고 반대가 0표여야 방향을 제안한다. 그 외에는 `NO_CONSENSUS`다. 상승 제안에 ORBIT의 상승 확인이 없으면 `VOLUME_UNCONFIRMED`로 관망한다. 나머지 합의는 `CONSENSUS`다. |

각 담당자의 계산 상태는 완료(`COMPLETE`), 기권(`ABSTAIN`), 자료 부족(`INSUFFICIENT`), 계산 오류(`ERROR`)로 표시한다. 방향은 상승(`LONG`), 하락(`SHORT`), 관망(`WAIT`)으로 별도 기록한다. 봉 수가 부족하거나 한 담당자의 계산 오류가 감지되면 의장 판단을 보류한다. 봉의 중복·누락, 미완성 봉, 잘못된 가격이나 마감 시각은 입력 검증에서 거부한다.

`inspect_market`은 서버가 만든 회의와 원자료를 검산한다. `run(market, "ALL")`은 봉에서 다시 계산한다. 두 경로 모두 [개별 근거 검산](../agents/paper_room_rule_evidence.py)과 [표결 검산](../agents/paper_room_minutes.py)을 거쳐 방향과 거부권의 일치 여부를 확인한다. 검토 전 방향과 최종 판단을 구분한다. 선택형 일별 모델의 표는 데스크 집계에 추가하지 않는다. 데스크의 하락 판단만으로 숏 포지션을 열거나 기존 원장을 변경할 수 없다.

## 과거 5,945개 구간의 일치 검사

로컬 `btc.csv`의 연속 5분봉 5,999개에서 처음 54개를 준비 구간으로 사용했다. 봉 시작 시각은 2026년 11월 29일 06시 50분부터 12월 20일 02시 40분까지 UTC 기준이다. 각 기준 봉까지의 55개만 잘라 기존 재생 기록과 새 계산을 대조했다. **5,945개 구간 모두 일치**했다.

| 기존 검토 사유 | 최종 방향 | 구간 수 |
|---|---|---:|
| `CONSENSUS` | 상승 | 255 |
| `CONSENSUS` | 하락 | 357 |
| `NO_CONSENSUS` | 관망 | 5,320 |
| `VOLUME_UNCONFIRMED` | 관망 | 13 |
| `VOLATILITY_VETO` | 관망 | 0 |

이 자료에는 APEX 거부 사례가 없었다. 별도 합성 경계값 검사에서 화면에 같은 2%로 표시되는 두 표본을 만들고, 반올림 전 값이 기준을 초과한 경우에만 거부함을 확인했다. 5,945개 구간은 이웃 구간끼리 54개 봉을 공유한다. 이 비교로 검증한 범위는 구현 간 일치 여부다. 원본 거래소의 진위, 독립 표본 수, 승률과 수익성은 입증하지 않는다.

### 재현 방법

저장소 루트에서 아래 코드를 실행한다. 사용한 CSV는 작업 환경에 보관한 파일로 저장소에 포함되지 않는다. 같은 파일의 위치가 다르면 `BTC_CSV`를 변경한다. 다른 기간의 파일은 해시와 집계가 달라진다. 아래 코드로 표의 결과를 재현했다.

```sh
BTC_CSV=/workspace/scratch/paper-room/btc.csv PYTHONDONTWRITEBYTECODE=1 python - <<'PY'
from collections import Counter
from hashlib import sha256
from os import environ
from pathlib import Path
from agents.analysis_desk_evidence import inspect_market, run
from agents.historical_ohlcv_quality_v244 import INTERVAL_MS, read_history, validate_candles
from agents.paper_room import LOOKBACK, replay

path = Path(environ["BTC_CSV"])
if sha256(path.read_bytes()).hexdigest() != "ea60a03f7e6c28b4b0887605da9116b53525dedcbc5f2335173b43f73d5abd39":
    raise ValueError("다른 CSV입니다.")
bars = read_history(path)
validate_candles(bars)
counts = Counter()
for end, step in enumerate(replay(bars, trace=True)["timeline"], start=LOOKBACK):
    window = bars[end-LOOKBACK:end]
    market = dict(bars=window, close_ms=window[-1]["timestamp_ms"] + INTERVAL_MS,
                  meeting=step["meeting"])
    audited = inspect_market(market)
    decision = audited["COMMANDER"]["decision"]
    if run(market, "ALL") != audited or decision != step["meeting"]["verdict"]:
        raise ValueError(f"{end}번째 봉의 판단 불일치")
    counts[step["meeting"]["review"], decision] += 1
print(len(bars), sum(counts.values()), counts)
PY
```

CSV 없이도 실행 가능한 계산·검산·모의 원장 회귀 검사 25건이 통과했다. 이 중 데스크 계산 8건은 [회의 검사](MEETING_ENGINE.md)와 중복된다.

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python -m unittest -q \
  test_paper_room_desk_evidence test_paper_room_rule_evidence test_paper_room
```

## PHASE 1 · 기존 판단 경로

[개발 현황](MASTER_PROGRESS.md)의 기준 커밋 `f12a2db`에서 **찬성표만으로 모의 진입이나 자동 운용을 승인할 수 없다.**

1. `agents/multi_agent_v26.py`의 `analyze()`는 BTCUSDT 5분봉에서 방향 일치 3표 이상, 반대 0표, APEX의 변동성 거부 없음이 모두 성립할 때 방향을 제안한다. QUANT는 기권한다. 기존 `confidence`에는 규칙별 고정값이 있어 승률이나 판단 가중치로 사용할 수 없다.
2. `agents/paper_room.py`의 `meeting()`은 가격 기반 지표들이 모두 매수를 지지해도 ORBIT의 거래량 확인이 없으면 `VOLUME_UNCONFIRMED`로 관망한다. 매도 의견은 기존 롱 청산에만 쓰인다. [위험 제한](RISK_MANAGEMENT.md)과 체결 검사는 뒤에서 다시 적용된다.
3. `paper_room_advisors.Advisor.predict()`는 방향이 최상위이며 추정 확률 50% 이상, 차순위와의 차이 10%p 이상일 때만 방향표를 낸다. `Panel.discuss()`는 위험 거부, 증거 누락, 명시적 반대, 제안과 일치하는 표 2개 미만 또는 관망 제안을 차례로 걸러낸다. 패널 적용 재생에서는 신규 매수만 거부할 수 있다. 별도 사전 예측 기록은 관측 원장을 바꾸지 않는다.
4. 모델 회의의 `ai_meeting_runtime.meeting_final_verdict()`는 데이터 부족을 최우선으로, GUARDIAN의 재검토 요구를 그다음으로 적용한다. 의장 발언과 실제 연구 상태를 구분해 보관한다.

## 후속 검증

`paper_room_vote_bounds.joint_vote_limits()`는 서로 다른 두 모델이 방향표 조건을 충족할 수 없는지 계산한다. 제외되지 않은 방향도 합의를 보장하지 않는다. [계수별 상한](paper_room.md#bound-probability-and-the-lead-over-both-rivals)과 [과거 검증 결과](PERFORMANCE_REPORT.md)를 함께 확인한다.

조직의 9개 최종 상태, 재검토 시각과 변경 조건, 비용 차감 기대값, 표본 크기·자료 최신성·근거 중복을 반영한 종합 판단은 후속 검증 대상이다. 기존 결론과 수정 이유를 따로 보존하고 SHIELD가 거부한 제안은 재투표로도 진입하지 못해야 한다.

## 오프라인 회귀 검사

기준 커밋에서 가격 지표만의 합의 거부, 훈련 시점, 표결 경계와 패널 권한 등 29건이 통과했다. [기존 신호·체결 순서](paper_room.md#causal-sequence-and-assumptions)를 참조한다. 저장소 루트에서 재실행한다.

```sh
PYTHONPATH=.:tests python -m unittest test_paper_room test_paper_room_advisors \
  test_paper_room_daily test_paper_room_vote_bounds
```

## 연구팀의 보수적 판단

[검토 엔진](../agents/analysis_team_review.py)은 15개 역할 ID, 의견 해시, 공통 근거의 일치 여부를 검증한다. 가격을 공통 근거로 사용하는 지표는 같은 묶음으로 기록한다. DEVIL은 CHART의 관측에 과거 실패 사례를 대조한다. ATLAS는 FLOW의 거래량 한계와 SHIELD의 거부 사유를 확인한다. 자료가 없는 역할의 발언은 만들지 않는다.

현재 지원하는 결과는 중지, 위험 제한, 자료 부족, 추가 분석, 관망이다. SHIELD의 일일 손실·낙폭 정지, 비용 검증 오류, 과거 시점과 누락된 필수 자료를 먼저 확인한다. 방향 의견이 있어도 독립 검증이 부족하면 추가 분석을 요청한다. 모든 연구 결과에 주문 차단이 적용되며, 기존 7인 회의의 결론이나 별도 모의 원장을 덮어쓰지 않는다.

## 회차 간 변경과 거부권

[검증 사례](../tests/test_paper_room_team_intervention.py)에서 시험용 확정봉 68개의 CHART 방향은 상승이었다. 급락을 가정한 69번째 봉을 추가해 다시 계산하자 하락으로 바뀌고 SHIELD의 거부로 최종 상태가 위험 한도 초과가 됐다. 실제 시장의 수익성 검증에 사용하지 않는 입력이다. 재투표는 변경된 역할만으로 다수결하지 않고 새로 저장한 15명의 관측과 위험 규칙을 검증한다. SHIELD 계산 실패 시 중지하고 직전 회차의 표를 재사용하지 않는다.

## 개인 한도 적용 순서

현재 봉과 검산한 원장 → 기존 위험 제한 확인 → 개인 한도의 추가 제한 → SHIELD와 EXECUTOR가 사용한 정책 버전·시각·값 대조 → 위험 결정 → 근거별 투표 순서로 검토한다. 정지 상태에서는 자료가 불충분해도 최종 결론이 거래 중지로 유지된다. 부분 관측·자료 부족·분석 오류가 있으면 내부 안전값은 WAIT이며 화면에서는 **판단 유보**로 구분한다. 방향표 집계와 별도로 한도 초과를 표시한다.

## PHASE 7 · 개인 모의 검토의 권한

개인 원장의 출발점은 7인 V26 회의의 최종 제출이다. COMMANDER 상승·ORBIT 확인·APEX 통과에 더해 [서버 심사](RISK_MANAGEMENT.md)와 관리자의 건별 요청이 필요하다. 관망, 하락, CSV 재생, 이전 한도, 동일 봉의 재요청과 다른 계정의 신호에는 진입 권한이 없다. 15인의 연구 투표는 기존대로 읽기 전용이다. 이전의 신규 전략 후보를 승격하거나 검증되지 않은 모델의 출력을 주문으로 바꾸지 않는다. 실제 체결 가능성과 투자 수익을 보장하지 않는다.

## PHASE 8 · 독립 재계산의 의미

[저장 회차 검산](../agents/analysis_team_session.py)은 원본 시세와 당시 사용 가능했던 입력의 식별자를 확인한 뒤 요청한 역할마다 기존 분석 알고리즘을 실행한다. 새 시세, 뉴스 또는 나중에 추가된 기억을 가져오지 않는다.

| 표시 | 기준 |
|---|---|
| 재계산 일치 | 두 의견 모두 검증 가능한 근거가 있고 표준화한 전체 결과가 같다. 부분 관측은 부분 관측 상태를 유지한다. |
| 재계산 불일치 | 원본과 재계산이 모두 검증 가능한데 결과가 다르다. 기존 의견과 새 검산 기록을 구별한다. |
| 재계산 불가 | 자료 부족이나 작업 실패로 원본 또는 재계산의 근거를 확인할 수 없다. |

원본 훼손과 회차 혼합은 요청 자체를 거절한다. 검산 결과는 투표, 신뢰도, 원래 판단, 위험 정책, 잔고에 반영되지 않는다. 원본 재현에 성공해도 미래 성과가 입증되지는 않는다.

## PHASE 9 · 판단의 사후 평가 기준

공개 Bybit BTCUSDT의 확정된 5분봉을 사용한다. 서버의 저널 기록 시각이 기준봉 마감부터 다음 마감 직전까지인 경우에만 현재 판단으로 인정한다. 발표가 들어간 진행 봉을 건너뛰고 다음 5분 경계의 시가와 그로부터 30분 뒤의 종가를 비교한다.

- 가격 변동률은 `100 × (마지막 종가 ÷ 첫 시가 − 1)`이다. 상승은 양수, 하락은 음수일 때 적중이다. 가격이 같으면 방향 예측은 빗나간 것으로 센다.
- 같은 팀, 담당자, 출처, 평가 구간에서 가장 먼저 제출한 판단 한 건만 표본에 포함한다. 첫 판단이 관망인 경우에도 나중에 낸 방향 의견을 소급 채택하지 않는다. 다른 구간끼리 일부 봉이 겹치면 별도로 표시한다.
- 수정 전과 후의 방향을 모두 **수정 후 평가 구간**에 대입한다. 첫 의견의 당초 결과는 원래 구간에 보존한다. 추세 분류는 신호 당시의 봉에서 계산한다.
- 중간에 진입하지 않았어도 가격 움직임은 관찰할 수 있다. 보류, 위험 제한, 거래 정지나 의장 검토를 수익성 근거로 사용하지 않는다. 이 결과로 SHIELD, 주문 또는 향후 표결을 변경하지 않는다.

## PHASE 12~13 · 예약 회의와 후속 검토

예약의 급변 기준은 안건을 여는 조건이다. 가격 변화율이 기준을 넘더라도 특정 방향으로 투표하지 않는다. 15명에게 같은 기준봉을 제공하고 최초 의견을 받은 뒤 기존 반론·의결 절차를 재현한다. 종료한 회의의 결정은 덮어쓰지 않는다.

[동일 계정 시나리오 01~09](../tests/test_paper_room_committee_path.py)에서는 합성 시세의 상승 추세와 마지막 봉의 음봉으로 ATLAS와 ORBIT의 결론이 갈린다. 연구팀에서는 DEVIL이 CHART의 판단과 반대 근거를 직접 인용한다. 사용자가 CHART에 질문한 뒤 새 하락 봉에서 방향이 바뀌며, SHIELD는 급격한 변동을 거부한다. 이 결정은 위험 한도 초과로 유지한다. 더 늦은 중립 구간의 별도 회의에서 관망이 나오고, 후속 돌파 구간에서는 추가 분석을 요청한다. 15인 내부에서 상승·하락 투표가 동시에 발생했다고 해석하지 않는다.

### 비교 자료의 판단 범위

HUNTER의 종목 순위는 최근 5봉 가격 변화의 순서다. 후보 조건은 방향과 무관하다. FLOW의 종가 차이는 거래소 간 비교에만 사용한다. 두 역할은 기존 PRICE·VOLUME 근거 분류와 PARTIAL·WAIT를 유지한다. 새 입력으로 찬성표가 늘어나거나 SHIELD의 자료 요구가 완화되지 않는다. 기존 V26 투표와 사전 등록 필터는 별도 경로에서 원래 BTC 입력만 사용한다.

### 보조 자료로 의결권이 늘어나지 않는지 확인

NOVA의 공식 금리 관측은 `MACRO`로 분류한다. 같은 체결 표본을 받은 WHALE·FLOW는 `VOLUME`에 함께 묶고, 입력 식별자가 다르면 검토를 거부한다. 부분 자료의 방향은 모두 `WAIT`다. 표본의 큰 거래와 매수·매도 집계가 같은 방향을 가리켜도 투표 가중치는 늘지 않는다. [원본 비교 시험](../tests/test_paper_room_source_frame.py)에서 같은 BTC 봉과 원장에 대해 금리·체결 자료 추가 전후의 역할별 투표, 최종 결론, 거부권, 신규 진입 차단과 원장 사용 여부를 대조했다.

### 이전 회의와 이번 투표의 분리

이전 검토의 시장 국면과 SHIELD 거부 여부는 MEMORY의 관찰 자료다. 과거와 같은 국면이 반복돼도 신규 진입 근거나 독립 표로 세지 않는다. 검토 직후 실제 판단은 관망·위험 한도 초과·거래 중지·추가 분석·자료 부족 중 하나다. 특정 방향을 선택하지 않은 결론은 이후 가격이 어느 쪽으로 가든 방향 적중으로 집계하지 않는다. 과거 여러 회의가 같은 봉을 검토했더라도 표본의 독립성이 확보되지 않는다.

### 내보내기와 판단 권한

보관 요청은 저장 당시의 입력 식별자·원본 의견·정책과 발언·표결을 대조한다. 재분석하기 전 표결의 오류도 숨기지 않는다. 새 시장 조회, 투표, 판단 변경, 승인이나 모의 원장 기록은 없다. 사후 가격 변화는 관망의 적중 여부를 판정하지 않는다.

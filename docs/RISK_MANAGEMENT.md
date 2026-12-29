# 위험 제한과 거부권

## PHASE 1 · 기존 BTC 모의 원장

[개발 현황](MASTER_PROGRESS.md)의 기준 커밋 `f12a2db`에서 `agents/paper_room.py`의 `POLICY`는 코드에 고정되어 있다. 아래 기준은 모의 실험에만 적용된다.

| 검사 시점 | 확인하는 값 | 처리 |
|---|---|---|
| 제안 | `multi_agent_v26.analyze()`가 최근 20개 수익률의 제곱평균제곱근을 계산한다. | 2% 초과 시 APEX가 신규 진입을 거부하고 보유분은 청산 대상으로 지정한다. |
| 봉 마감 | `_Book._risk()`가 실현·미실현 손익을 포함한 평가액을 계산한다. 날짜는 봉 시작 시각의 UTC 기준이다. | 하루 시작 평가액 대비 2% 이상 손실이면 당일, 고점 대비 5% 이상 하락하면 해당 실행 내내 신규 진입을 차단한다. 보유분은 청산을 요청한다. |
| 보유 중 | `_Book.close_bar()`가 모의 체결가 대비 종가와 보유 기간을 계산한다. | −0.6% 이하, +1.8% 이상, 반대 방향 합의, 12봉 도달 중 하나라도 충족하면 전량 청산을 요청한다. 체결 가격은 보장되지 않는다. |
| 체결 시도 | `_Book._execute()`가 신호 봉 거래량과 매수 비용을 확인한다. | 거래량 1% 초과 시 체결을 거절한다. 거절된 매도는 최초 사유를 유지한다. 매수 총비용이 평가액의 20%를 넘으면 진입을 거절한다. |

`paper_room_checks.verify_risk()`와 `Settlement`가 진입 누락, 청산 사유, 수량, 비용과 평가액을 다시 계산한다. `assess()`는 시세 지연과 예측 누락도 보고한다. [손실 한도 화면](analysis_workspace.md#reading-paper-loss-limits)에서 일일 중지와 누적 낙폭 중지를 구분한다.

## 후속 검증

기존 원장에는 관리자가 한도를 설정하고 변경 이력과 적용 시각을 보존하는 기능이 없다. 다자산 노출·상관관계, 연속 손실, 관리자 긴급 정지·재개도 별도로 검증해야 한다. SHIELD는 적용 시점의 정책 버전과 거부 근거를 보존하고 필수 입력 누락, 계산 실패, 한도 초과 시 신규 진입을 차단해야 한다. 의장 결정과 중복 요청도 같은 검사를 거치며 기존 보호 청산은 계속 가능해야 한다.

## 오프라인 회귀 검사

기준 커밋에서 [위험 재검산](paper_room.md#continuous-risk-replay-on-inspected-data)과 [지연된 보호 청산](paper_room.md#verify-protective-exits-and-interpret-a-pending-sale) 등 28건이 통과했다. 저장소 루트에서 재실행한다.

```sh
PYTHONPATH=.:tests python -m unittest test_paper_room_checks test_paper_room_entry_checks \
  test_paper_room_exit_guard
```

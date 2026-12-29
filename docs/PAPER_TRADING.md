# 모의 원장과 예측 평가

## PHASE 1 · 성격이 다른 세 기록

[개발 현황](MASTER_PROGRESS.md)의 기준 커밋 `f12a2db`에서 실거래와 주문 전송은 비활성이다. 아래에서 `i`는 신호를 계산한 BTCUSDT 5분봉의 번호다.

| 경로 | 시점과 증거 | 용도 |
|---|---|---|
| [과거 재생](paper_room.md#causal-sequence-and-assumptions) | `agents/paper_room.py`의 `replay()`는 55번째 확정봉부터 판단한다. `i+1` 시가부터 모의 체결할 수 있다. 다음 봉이 없으면 대기한다. | 10,000 가상 USDT로 시작해 평가액의 10%를 목표로 롱을 보유하거나 현금으로 대기한다. |
| [사전 예측 기록](paper_room.md#save-local-forecasts-before-the-scored-interval) | `paper_room_forward_votes.record()`가 직접 관측한 신호를 `i+2` 시가 전에 저장한다. `_summarize()`는 첫 기록을 기준으로 7봉 간격에서 `i+2`와 `i+8`의 시가를 비교한다. | 종료 봉까지 관측한 뒤 채점한다. 중간에 직접 수신한 기록이 빠지면 공백으로 남긴다. 복구한 가격으로 당시 예측을 만들지 않는다. |
| [지연 체결 비교](paper_room.md#compare-paper-fills-after-evidence-arrives) | `paper_room_delayed.compare()`는 동일한 수신 기록으로 규칙만 적용한 경우와 모델 거부권을 추가한 경우를 각각 기본·두 배 비용으로 재생한다. 최초 체결 후보는 `i+2` 시가다. | 매수에는 사전 예측 기록이 필요하다. 청산은 예측 누락으로 막지 않는다. 비교 결과는 원장에 반영하지 않는다. `historical()`은 과거 민감도 실험이다. |

`offline_paper_execution_v145.simulate_fill()`은 편도 기준 전체 스프레드 2bp의 절반과 슬리피지 3bp를 가격에 반영하고 체결 금액의 5.5bp를 수수료로 차감한다. `OfflineTradeSession.apply_fill()`이 체결을 반영한다. 거절 시 비용은 부과하지 않는다. [현금·비용 대조](paper_room.md#reconcile-cash-and-execution-costs)와 [위험 제한](RISK_MANAGEMENT.md)을 함께 확인한다.

## 복구와 후속 검증

정지한 세션은 `paper_room_backup.backup()`과 `restore()`로 [별도 경로에 복원](paper_room.md#back-up-and-restore-a-stopped-room-offline)한다. `paper_room_reopen.reopen()`으로 [외부 보관 결과와 대조](paper_room.md#reopen-a-stopped-room-from-saved-results)한다. 사전 예측의 중복 방지는 기록 단위로 검증했다. 사용자 회의별 가상 주문의 중복 방지, 지정가·부분 체결·취소, 재시작 후 미체결 잔량과 비용 재현은 별도 검증 대상이다.

## 오프라인 회귀 검사

기준 커밋에서 체결 순서, 손익, 지연 비교, 백업·재개, 중복 예측과 조기 채점 방지 등 57건이 통과했다. 저장소 루트에서 재실행한다.

```sh
PYTHONPATH=.:tests python -m unittest test_paper_room_delayed test_paper_room_backup test_paper_room_reopen \
  test_paper_room_forward_votes.ForwardVotesTests.test_restart_and_retries_leave_unique_immutable_forecasts \
  test_paper_room_forward_votes.ForwardVotesTests.test_no_early_scoring_and_fixed_nonoverlapping_grid
```

## 연구 회의와의 경계

개인 위험 한도는 연구용 모의 진입 비용과 수량을 검토한다. 기존 관측 원장의 잔고, 비용과 한도를 읽어 원장 검증 후 개인 제한을 추가한다. 연구팀의 정지·재개는 공개 시세 수집과 독립 모의 원장의 기존 관측을 중단하지 않는다. 재개 여부와 관계없이 연구 결과의 `orders_enabled`와 `used_for_book`은 false다. 기존 주문과 신규 회의의 연결은 [출시 조건 08·10](RELEASE_CHECKLIST.md)에서 별도로 검증한다.

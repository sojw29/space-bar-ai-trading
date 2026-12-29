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

## PHASE 7 · 개인 모의 원장 사용법

1. **내 보관함**에 로그인한다. **분석가 회의 → 이름 → 상세 분석 · 질문 → 회의**에서 7명을 소집해 최종 의견을 제출한다. 공개 Bybit BTCUSDT의 확정된 5분봉과 일치해야 한다.
2. **개인 모의 원장**으로 이동한다. 제출한 상승 의견을 재계산한 뒤 SHIELD와 EXECUTOR가 자금과 한도를 각각 검산한다. 거부됐다면 표시된 근거와 [위험 조건](RISK_MANAGEMENT.md)을 확인한다. 15인 검토의 관망이나 추가 분석 요청은 주문으로 바뀌지 않는다.
3. 검토를 통과한 같은 봉에서 **시장가** 또는 **지정가**를 고르고 **모의 매수 요청**을 누른다. 다른 탭의 변경이나 한도·시세 변경은 이전 요청을 무효화한다. 지정가 상한은 신호 종가다.
4. 다음 체결 가능 봉 마감 시각에 **모의 원장 갱신**을 누른다. 미체결 매수 잔량은 해당 봉 마감 전에 취소할 수 있다. **전량 모의 매도**도 후속 확정봉에서 갱신해야 체결된다. 매도가 남아 있는 동안 추가 주문은 불가능하다.
5. 완료 내역의 회의 제출 번호, 진입·청산 시각, 비용 전후 손익과 종료 사유를 확인한다. 다음 기준 봉에서 연구 회의를 열면 MEMORY가 이미 확정된 결과를 인용한다.

### 계산과 시각

[개인 원장](../agents/analysis_paper_book.py)은 체험 계정별로 가상 10,000 USDT에서 시작한다. 현금 범위의 단일 매수 포지션만 취급한다. Bybit 무기한 가격 자료를 참조하며 레버리지·숏·펀딩비는 적용하지 않는다. 관측용 계좌와 개인 계좌의 잔고는 합치지 않는다. 신규 수량은 평가액의 10%를 신호 종가로 나눈 값이다.

- 주문 생성 시각은 SQLite에 기록한 서버 시각이다. 예를 들어 09시 55분 10초에 요청했다면 10시부터 10시 05분까지의 봉이 완전히 마감됐을 때 첫 체결을 계산한다. 시작 시각이 요청과 같은 봉도 제외한다.
- 개인 모의 시장가는 V146의 확정봉 **종가** 모형이다. 실시간 호가를 예측하지 않는다. 매수는 종가에 4bp를 더하고 매도는 4bp를 뺀다. 그중 1bp는 편도 스프레드, 3bp는 슬리피지다. 여기에 체결 대금의 5.5bp를 수수료로 부과한다. 지정가는 비용 조정 체결가가 상한 이하인 경우에만 배정한다. 캔들 저가가 한 번 닿았다는 사실만으로 체결하지 않는다.
- 개인 참여 한도와 거래량으로 부분 체결을 계산한다. 0 거래량·가격 미도달 봉도 유효기간에 포함해 세 번째 체결 가능 봉이 지나면 잔량을 만료한다. 보호 매도 잔량은 갱신 때 다시 예약할 수 있다. V149가 진입 수수료를 보유 수량에 배분하므로 순손익에서 스프레드·슬리피지·수수료를 재차 차감하지 않는다.
- 신호 이후 마감한 봉을 순서대로 검토한다. 보유 중 손실 0.6%, 상승 1.8%, 일일 정지, 낙폭, 변동성 거부, 하락 합의 또는 12봉 제한이 발생하면 잔여 매수를 중지하고 갱신 시점에 전량 보호 매도를 예약한다. 지연된 갱신으로 이전 봉에 소급해 매도를 만들지 않는다.

### 복구 범위

[인증 세션](../agents/analysis_paper_session.py)은 요청 번호, 제출 번호, 시세와 정책, 원장 검산 결과를 같은 저널에 보관한다. 최근 체결·취소 이력과 전량 청산 건을 각각 최대 30건 표시한다. 원장 재생 금액이 기존 기록과 달라지면 정산을 거부한다. 8시간 세션이 끝나면 다시 로그인한다. 체험 계정의 보관 기간은 생성 후 7일이다.

200봉 이내의 갱신을 권장한다. 더 긴 간격에는 현재 시세와 이전 원장 양쪽에 겹치는 검산된 Bybit 이력이 필요하다. 중간 자료가 비거나 이미 관측한 봉이 변경되면 정산을 보류한다. 보호 처리용 기록은 일반 한도 외에 최대 16건과 1 MiB의 추가 한도가 있다. 무기한 복구나 거래량 부족 시 청산을 보장하지 않는다. 화면을 닫으면 개인별 체결과 보호 주문을 자동으로 처리하지 않는다.

## PHASE 8 · 손익과 거부 사유 묻기

**연구 → 업무·질문**에서 MEMORY에게 ‘최근 개인 모의 청산 손실과 비용은?’이라고 묻는다. 해당 회차가 인용한 이전 전량 청산 결과와 제출 번호를 확인한다. SHIELD에 ‘거부한 이유는?’이라고 물으면 그 회차의 위험 검토와 관측 원장 보유 여부를 확인할 수 있다. 개인 계정이 이미 청산했더라도 독립 관측 원장에서 포지션을 보유 중일 수 있다. 원장 갱신과 정산은 기존 전용 버튼에서 처리한다.

## PHASE 9 · 회의 평가와 모의 정산

- **연구 → 개인 모의 원장**은 본인이 요청한 주문과 실제 모의 체결, 비용, 현금, 보유량을 보여준다. 체결 조건과 위험 한도는 이전과 같다.
- **연구 → 회의 성과 감사**는 제출 이후 고정된 30분 동안의 가격 변화를 기록한다. 유보와 미진입도 남긴다. 기준 시각, 시가, 종가, 출처, 참조 번호를 확인할 수 있다. 개인 매매와 기간이 다를 수 있으며 체결·비용을 가정하지 않는다.
- 두 동작은 독립적으로 요청한다. 평가해도 미체결 잔량과 보유 수량, 실현 손익, SHIELD 정책은 바뀌지 않는다. 모의 원장 갱신도 평가를 자동 실행하지 않는다. 계좌 인증, 실제 주문 및 송금 경로는 없다.

### 필터 연구의 재현과 보고서 복구

`def7daa`의 [코드](../agents/paper_room_filter_trial.py)로 [등록된 구간](paper_room_trials/filters)을 검증한다. 11월 보관 묶음에서 세 파일을 같은 디렉터리에 둔다. `plan.json`과 `protocol.json`은 저장소와 동일하며 `archive.json`은 당시 응답을 보관한 파일이다. 같은 기간을 다시 다운로드하면 응답 시각과 파일 해시가 달라질 수 있다. 원본 파일을 덮어쓰지 않는다.

```sh
d=november
plan=b57152424b1b88e6e0835c1023e35fa89a111e0df2519bbcf3c1fc98088190df
protocol=48d70c34e03218e81e4748217f470468190fa56b5966ac06229ca8c3d2eba6ca
archive=89ba6a6fadf5ef349fd74b8ddc0b8649c80b5db1ba8efd6954f6c1e3adee04f6
report=812d9c5faeefbefce84678cacc93e11509e01bcc878ffa76d3041efca07de341
python -m agents.paper_room_filter_trial score "$d/plan.json" "$plan" "$d/protocol.json" "$protocol" "$d/archive.json" "$archive" review.json
python -m agents.paper_room_filter_trial restore "$d/plan.json" "$plan" "$d/protocol.json" "$protocol" "$d/archive.json" "$archive" review.json "$report" restored.json
```

심사 미달은 보고서를 작성하고 종료 코드 2를 돌려준다. `restore`는 입력·코드·보고서 해시와 재계산 결과까지 일치할 때만 새 경로에 복구한다. 원장과 운용 전략을 바꾸지 않는다. 기존 분석 서버 실행 옵션에 `--filter-trial "$d" "$protocol" "$archive"`를 더하면 시작할 때 재계산한 집계가 **백테스트 → V26 필터 검증**에 표시된다. 개별 가격 원본이나 계정 정보를 브라우저에 보내지 않는다. 별도 묶음이 없거나 검증에 실패해도 기존 CSV 분석은 유지된다.

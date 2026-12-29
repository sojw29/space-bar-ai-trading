# SPACE BAR · 전문 역할과 분석 범위

## PHASE 2 · 역할 계약

[역할 등록부](../agents/analysis_team_roles.py)는 15개 직무의 식별자, 전문 분야, 담당 업무, 분석 원칙, 판단 권한, 최초 분석 입력, 도구 설명, 협업 대상과 기존 역할 출처를 정의한다. 각 `Role`은 변경할 수 없고, 개인 기록과 실행 상태를 포함하지 않는다. 등록된 직무 수와 실제 분석을 수행한 인원은 구분한다. 실행 여부와 근거는 해당 회의의 개별 의견에서 확인한다.

`sources`는 최초 분석에서 읽을 수 있는 필드의 상한이다. `tools`는 로컬 작업 설명이다. 이 목록을 이용해 함수를 동적으로 호출하거나 외부 계정에 접근할 권한은 없다. ATLAS는 SHIELD의 거부를 해제할 수 없다. EXECUTOR를 포함한 모든 역할에 실제 주문과 자금 이동 권한이 없다.

## 기존 코드와 역할별 검증 과제

아래 표의 기존 코드 열은 이전 버전의 재사용 후보를 표시한다. 마지막 열의 과제는 역할 등록만으로 완료 처리하지 않는다.

| 역할과 직책 | 최초 분석 허용 입력 | 기존 코드에서 확인한 기능 | 별도 검증할 사항 |
|---|---|---|---|
| ATLAS 최고투자책임자 | bars, risk | 기존 회의의 COMMANDER가 이견과 미해결 사안을 요약 | 독립 의견 공개 후에만 종합하고 위험 거부를 보존 |
| NOVA 거시경제 분석가 | news, macro | `news_taxonomy_v128`의 통화정책 주제 분류 | 정책 기사와 실제 경제지표 발표값을 구분하고 발표 전 자료 차단 |
| CHART 기술적 분석가 | bars | `analysis_app.chart_studies`와 V26의 추세·돌파·모멘텀 | 동일 가격 근거 중복 방지와 완성된 시간대별 캔들 검증 |
| WHALE 대형 자금 분석가 | onchain | 기존 캔들만으로 대규모 송금 확인 불가 | 검증 가능한 온체인 출처가 없으면 보류하고 의도 추정 금지 |
| PULSE 뉴스 및 심리 분석가 | news | `paper_room_news.parse_rss`와 `news_event_clustering_v136.cluster` | 게시 주장 시각과 실제 수집 시각, 중복 사건, 외부 명령문 분리 |
| QUANT 퀀트 연구원 | bars, statistics | `analysis_evaluation.evaluate`와 `analysis_folds.chronological_screen` | 평가 시점, 표본, 비용, 독립 검증 구간과 보정 오차 입증 |
| FLOW 시장 수급 분석가 | bars, flow | V26과 일별 ORBIT의 거래량 및 캔들 방향 | 거래량을 호가 불균형, 미결제약정 또는 청산 체결로 해석하지 않기 |
| HUNTER 투자 기회 발굴 전문가 | bars, universe | `ohlcv_indicators_v225`의 BTC·ETH·SOL 거래소별 관찰 | 일치하는 기간의 종목만 비교하고 단일 종목 입력에서 순위 보류 |
| STRATEGY 전략 설계자 | bars, statistics | `paper_room.replay`와 `walkforward_selection_v120.walkforward` | 별도 평가 구간의 비용·위험 검증과 사용자 검토 전 자동 승격 금지 |
| SHIELD 최고리스크관리자 | bars, risk, ledger | V26 APEX의 변동성 제한과 `paper_room_checks.verify_risk` | 필수 자료 누락, 계산 오류, 손실 한도 초과 시 신규 모의 진입 차단 |
| DEVIL 반대 의견 전문가 | bars, statistics, risk | `paper_room_venues.compare_rule_inputs`의 거래소별 판단 차이와 기존 GUARDIAN의 검토 | 개별 발언 ID와 관측값을 인용한 반박과 재검토 |
| EXECUTOR 모의매매 담당자 | bars, ledger, risk | `offline_paper_orders_v146.PaperOrder`와 `offline_paper_execution_v145.simulate_fill` | 별도 모의 엔진 간 체결 가정, 비용, 중복 실행과 재시작 대조 |
| AUDITOR 성과 감사관 | ledger, outcomes | `paper_room_forward_votes.verified_records`의 기존 예측 검산 | 평가 기한이 지난 의견과 실제 모의 손익을 연결하고 실패도 보존 |
| MEMORY 조직 기억 관리자 | memory | `ai_meeting_archive.read_archive`의 과거 회의 열람 | 소유자, 생성 시각, 현재 회의 제외 및 미래 기록 차단 |
| SECRETARY 비서실장 | news, ledger | `paper_room_minutes.minutes`와 `ai_meeting_archive.render_report` | 실제 사건과 회의록을 인용하는 한국어 보고, 미해결 업무 추적 |

## 출처와 호환성

새 역할은 `organization:ATLAS`처럼 저장한다. `legacy`는 기존 이름을 바꾸지 않고 관련 구현을 찾는 참조 목록이다. 접두사는 아래 모듈을 나타낸다.

| 접두사 | 원본 | 원래 의미 |
|---|---|---|
| `v26:` | [multi_agent_v26](../agents/multi_agent_v26.py) | ATLAS 추세, ORBIT 거래량, ECHO 돌파, PULSE 가격 모멘텀, QUANT 판단 보류, APEX 변동성 제한 |
| `daily:` | [paper_room_advisors](../agents/paper_room_advisors.py) | ATLAS·ORBIT·ECHO가 서로 다른 특징을 사용하는 로컬 분류 모델 |
| `v233:` | [agent_research_runtime_v233](../agents/agent_research_runtime_v233.py) | ATLAS 이동평균, QUANT 거래량 비율, GUARDIAN 권한 제한, COMMANDER 관찰 요약 |
| `meeting:` | [ai_meeting_runtime](../agents/ai_meeting_runtime.py) | ATLAS·QUANT·GUARDIAN의 분석 및 상호 검토 후 COMMANDER의 결론 |

예를 들어 `v26:PULSE`는 CHART의 관련 구현이다. 새 `organization:PULSE`의 뉴스 분석 기록과 합치지 않는다. 기존 COMMANDER를 ATLAS와 SECRETARY가 함께 참조해도 투표 수는 늘어나지 않는다. V26의 고정 신호 점수는 적중 확률로 표시하지 않는다. 일별 모델의 평가 결과도 새 역할의 실적으로 이전하지 않는다.

## 실행 경계와 검증

[공통 엔진](../agents/analysis_team.py)의 `frame`은 서버가 확인한 BTCUSDT 5분봉을 기준으로 분석 시점을 고정한다. 과거 CSV와 지연 시세에 현재 뉴스나 원장을 붙이지 않는다. 현재 자료에서는 뉴스와 일치하는 모의 원장, 위험 한도, 검산된 기존 예측 결과를 조건부로 받는다. 거시 지표, 온체인, 호가, 여러 종목의 동시 비교, 독립 검증 통계, 장기 기억은 각 입력의 출처와 기준 시각을 별도로 검증해야 한다.

- `observe`와 `analyze`는 최초 의견 전에 허용된 자료만 전달받는다. `propose`와 `explain`은 원래 의견의 근거와 조건을 사용한다.
- `question`, `challenge`, `respond`, `revise`는 대상 의견과 변경 근거를 연결한다. 전체 회의 진행과 사용자 개입은 [회의 문서](MEETING_ENGINE.md)에서 별도로 추적한다.
- `vote`, `review`, `remember`, `evaluate`는 판단, 재검토, 저장, 사후 평가를 구분한다. `PARTIAL`, `INSUFFICIENT`, `ERROR`를 방향성 표로 쓰지 않는다. 가격 방향의 적중 여부와 비용 반영 모의 손익은 각각 평가한다.

등록부 테스트는 역할 순서와 ID, 변경 방지, 협업 대상, 입력별 접근 범위와 기존 역할 17개의 출처 구분을 검사한다. 4개 테스트가 통과했다. 역할별 계산, 실제 외부 자료 연결, 모바일 동작과 수익성은 이 테스트의 대상에서 제외된다.

```sh
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=.:tests python -m unittest -v test_paper_room_team_roles
```

단계별 실행 결과, 브랜치와 추가 비용은 [개발 현황](MASTER_PROGRESS.md)과 [성능 보고](PERFORMANCE_REPORT.md)에 기록한다.

## 연구 탭 · 15명 실행 기록

기존 7명의 규칙과 의장 판단은 그대로 유지한다. 체험 계정에서 **상세 분석 · 질문 → 연구 → 15명 독립 분석**을 누르면 다른 역할의 최초 의견을 전달하지 않고 역할별 프로세스를 실행한다. 계산 중 발생한 예외·시간 초과는 해당 역할의 오류로 남는다. 의사결정에 쓰는 규칙과 연구용 의견을 합산하지 않는다.

| 담당 모듈 | 실제 계산 또는 보류 범위 |
|---|---|
| [시장 분석](../agents/analysis_team_signals.py) | CHART는 이동평균 배열과 직전 범위, RSI·ATR·ADX·MACD·밴드·거래량 가중 가격 근삿값과 완결된 상위 시간대를 계산한다. QUANT는 같은 추세 구간의 후속 수익률을, STRATEGY는 돌파·복귀 조건별 과거 표본을 집계한다. 두 값은 비용 차감 이전 관측이다. 기본 입력에서 FLOW는 상대 거래량을, HUNTER는 BTC 후보 조건을 확인한다. 추가 비교 자료의 범위는 아래에 기록했다. |
| [통제와 감사](../agents/analysis_team_controls.py) | ATLAS는 시장·위험 자료로 안건을 정한다. DEVIL은 이후 종가가 확인된 과거 이탈 중 유지 실패를 센다. SHIELD는 모의 잔고와 위험 기준, EXECUTOR는 별도 가상 비용을 검토한다. AUDITOR는 종결 거래·순이익·표본과 검증된 기존 일별 예측 점수를 구분한다. |
| [뉴스와 기록](../agents/analysis_team_context.py) | PULSE는 제목·출처·시각을 재검증해 사건을 묶는다. NOVA는 거시 기사만으로 공식 지표를 추정하지 않는다. WHALE은 온체인 출처가 없어 보류한다. SECRETARY는 같은 시각에 확인한 시세 관련 뉴스와 원장 상태를 요약하고 MEMORY는 해당 계정에서 기준 봉 이전에 제출한 같은 출처의 의장 결론만 집계한다. |

현재 모듈은 규칙과 통계 계산을 사용한다. 자유 대화형 모델이나 유료 데이터 공급자와 연결하지 않았다. 분석 가능, 일부 자료만 확인, 자료 부족, 계산 오류를 구분한다. 과거 CSV 재현에는 이후의 뉴스·모의 원장·개인 기록을 붙이지 않는다. 주체별 도구 호출은 정해진 로컬 코드로 제한한다. 프로세스 분리는 장애 전파를 줄이기 위한 것으로 신뢰할 수 없는 임의 코드를 실행하는 보안 격리 환경으로 사용하지 않는다.

### SHIELD와 EXECUTOR의 개인 위험 설정

[개인 한도](RISK_MANAGEMENT.md)는 위험 자료를 받을 수 있는 역할에만 전달된다. SHIELD는 정지 여부와 한도 위반을, EXECUTOR는 동일한 버전으로 수량과 비용을 확인한다. 둘 중 하나라도 계산하지 못하면 정지를 해제할 수 없다. ATLAS와 DEVIL은 일일 손실·낙폭 정지와 적용 한도를 확인할 수 있다. 사용자가 설정을 바꾸기 전의 기존 의견은 변경 전 형식으로 재현한다.

## PHASE 7의 역할 연결

| 주체 | 검증한 기능 | 제약 |
|---|---|---|
| 기존 7인과 COMMANDER | 원래 여섯 표와 APEX를 재계산해 최종 의견 번호에 묶는다. | 제출만으로 개인 원장에 매수하지 않는다. |
| SHIELD | 현재 봉·관측 원장, 관리자 정책과 별도의 개인 한도를 대조한다. 진입을 거부하고 남은 매수를 중지한다. | 보유 시점의 개별 자산만 검증한다. |
| EXECUTOR | 매수·매도 비용 검산과 개인 원장의 분할 체결, 취소, 잔액 복구를 연결한다. | 실제 주문 인터페이스가 없다. 체결에는 수동 갱신이 필요하다. |
| MEMORY | 동일한 계정·종목·출처의 이전 최종 의견과 전량 청산 성과를 연결한다. 가격 손실과 비용으로 인한 손실을 구분한다. | 체험 계정의 최근 제출 100건 안에서 확인한다. |
| AUDITOR | 기존 독립 관측 원장의 완료 거래와 비용을 평가한다. | 개인 거래를 포함한 전체 조직 성과 감사는 남아 있다. |

MEMORY는 청산 마감과 실제 저장이 모두 끝난 후 더 늦은 회의부터 결과를 읽는다. 시간, 순번, 비용 합계, 출처 또는 참조 회의가 맞지 않으면 해당 성과를 제외한다. 개인 체결 결과는 신뢰도·투표·전략 가중치를 변경하지 않는다. [검증 코드](../tests/test_paper_room_personal_memory.py)에서 같은 시점, 미래, 중복, 다른 종목과 출처, 비용 불일치를 검사한다.

## PHASE 8 · 저장된 의견을 읽는 담당자

[답변 모듈](../agents/analysis_team_answers.py)이 선택한 회차의 실제 의견과 최종 검토를 대조한다. 한 명씩 질문하거나 아래 부서와 전체 연구팀을 지목할 수 있다. 한 명이 여러 부서에서 중복 응답하지 않는다.

| 대상 | 참여자 | 질문 예시 |
|---|---|---|
| 시장 분석실 | NOVA, CHART, WHALE, PULSE, FLOW, HUNTER | 이번 분석에 빠진 자료를 알려줘. |
| 전략 연구실 | QUANT, STRATEGY | 과거 유사 구간과 전략의 한계를 알려줘. |
| 리스크·감사실 | SHIELD, DEVIL, EXECUTOR, AUDITOR | 거부 사유와 비용 근거는? |
| 운영실 | ATLAS, MEMORY, SECRETARY | 이전 회의와 청산 결과를 알려줘. |
| 전체 연구팀 | 위 15명 | 반대 의견만 모아줘. |

개인의 원본 근거를 답변 단위로 인용한다. 과거의 거래 결과를 조회할 때는 MEMORY, 독립 관측 원장을 확인할 때는 SHIELD·EXECUTOR·AUDITOR를 선택한다. 과거 유사 구간의 평균과 미래 수익 확률은 다른 값이다. QUANT는 후자를 추정하지 않는다.

[업무 찾기](../agents/analysis_team_instructions.py)는 한국어 규칙을 사용한다. 이름이 겹치는 ATLAS·QUANT·PULSE는 ‘7인’ 또는 ‘V26’을 붙이면 기존 분석가에게, 이름만 명시하면 연구팀에게 연결한다. ORBIT·ECHO·APEX·COMMANDER의 기존 ID와 업무를 유지했다. 선택한 7인 분석가의 **질문** 버튼은 해당 분석가에게 바로 묻는 경로다.

선택적 `TopicClassifier`는 미분류 질문을 담당자와 주제로 분류하는 어댑터다. 프리뷰 서버에는 외부 모델을 연결하지 않았다. 계정 정보, 저장 회의, 뉴스 원문과 주문 도구를 전달하지 않는다. 분류 결과가 허용된 담당자와 다섯 가지 업무에 속하지 않거나 오류가 발생하면 수동으로 대상을 선택한다.

## PHASE 9 · 최초 판단과 이후 가격의 대조

같은 이름을 쓰는 ATLAS와 PULSE도 7인 규칙 회의와 15인 연구팀에서 각각 별도 기록을 갖는다. 기존 7명은 제출 당시 마지막 55봉으로 전원 재검산한다. 연구팀은 회의 자료의 식별자와 역할별 입력, 의견 식별자를 대조한 뒤 각자의 `Agent.evaluate()`를 호출한다. 최초 관측에 실패한 역할이 재검산만으로 표를 얻을 수 없다.

**연구 → 회의 성과 감사 → 담당자별 방향 적중률**에서 상승·하락 의견의 표본 수, 적중, 오판, 유보, 중복과 시장 추세별 결과를 본다. 같은 구간에서 두 번 방향을 제시한 경우에만 수정 전후 개선과 악화를 비교한다. 자료 부족이나 관망을 적중으로 세지 않는다. 신뢰도나 투표 가중치를 조정하지 않는다.

다음 기준봉 이후의 연구 회의에서 MEMORY에게 “지난 회의 예측이 맞았어?”라고 물으면 최근 평가의 원본 번호, 발표 이후의 구간과 가격 변동을 인용한다. 의장이 위험 제한이나 관망을 택한 경우 적중 판정을 보류한다. 개인 청산 비용 질문에는 모의 원장 근거를 쓴다. 최근 100개 기억에 요약된 기록만 전달한다. 전문 역할이 다른 사람의 개별 표를 기억 입력으로 받지 않는다.

## PHASE 12 · 정기 보고 역할

[예약 보고](../agents/analysis_schedule_reports.py)는 15인 회의의 최초 의견과 동일한 분석기를 사용한다. 새로운 투표권이나 역할 ID를 추가하지 않는다. 아침에는 시각·가격·직전 종가 대비 변화와 검토 결과를, 마감·주간·월간에는 개인 평가와 모의 청산 실적을 함께 표시한다. SHIELD의 차단은 검토 결과에 반영되고, 점검할 만기 자료는 기존 감사기로 보낸다. 평가 결과는 더 늦은 회차에서만 MEMORY의 근거가 된다. 기사 출처나 외부 데이터가 없는 역할의 상태는 수동 분석과 같다.

### 동시점 종목과 거래소 비교

- 서버에서 `--public --sandbox-dir <비공개 계정 폴더> --compare-peers`를 설정하면 [공개 수집기](../agents/analysis_peers.py)가 검증된 BTC 마감에 맞춰 Bybit 무기한 ETHUSDT와 SOLUSDT를 순서대로 조회한다. 마감마다 종목별 최대 1회이며 429 등 공급자 대기는 BTC 차트와 공유한다. 기존 `--compare-okx`도 설정하면 정렬이 검증된 BTC-USDT-SWAP 자료를 재사용한다. 별도 계좌나 API 키는 필요 없다.
- [회의 입력](../agents/analysis_peer_frame.py)은 기준 시각까지 검증된 마감 직전 21개 봉과 출처, 종목, 수신 시각, 제공 가능한 거래소 시각만 보존한다. 각 수신본에서 200개 봉을 먼저 검사한다. 현재 BTC와 마감이 다르거나 이전 기록과 겹치는 봉의 값이 바뀌면 그 자료는 제외한다. 과거 CSV나 이미 제출한 회의에 이후 수신분을 섞지 않는다.
- [HUNTER](../agents/analysis_peer_signals.py)는 BTC와 유효한 비교 종목의 최근 5봉 종가 변화율 순위와 BTC 대비 차이(%p), 이전 5봉 변화율을 보여준다. 동률은 같은 순위다. 후보는 기존 규칙대로 거래량이 직전 20봉 평균의 1.3배 이상이며 절대 변화율이 0.3%를 초과할 때만 표시한다. 변동 방향과 순위만으로 채택하지 않는다. 종목이 하나면 순위를 매기지 않는다.
- FLOW는 거래소별 직전 20봉 평균 대비 거래량과 OKX 대비 Bybit 종가 차이 `10,000 × (Bybit / OKX − 1)`을 bp로 표시한다. 체결 방향, 호가 스프레드와 미결제약정은 확인할 수 없다. 양쪽 자료가 모두 있어도 두 역할은 부분 관찰과 판단 보류를 유지한다.

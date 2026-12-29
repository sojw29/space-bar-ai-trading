# 모바일·웹 검증 기록

## PHASE 1 · 기존 기능 기준선

기준은 [초안 PR #1081](https://github.com/sojw29/space-bar-ai-trading/pull/1081)의 `work/refresh-start-recovery` 브랜치와 커밋 `f12a2db`다. 아래 결과는 2026년 12월 23일의 검증 기록이다. 이후 변경분은 별도로 재검증한다.

| 화면 | 구현과 데이터 | 보존할 동작 |
|---|---|---|
| 비공개 분석 앱 | `agents/analysis_app.py`와 `web/analysis/`에서 `/api/analysis` 및 해시로 식별하는 과거 검증 결과를 읽는다. | `#home`, `#meeting`, `#paper`, `#test`, `#news`, `#report`의 직접 링크, 선택한 캔들, 기준 시각이 고정된 보고서를 유지한다. |
| 설치와 재접속 | `app.webmanifest`, `app.css`, `worker.js`가 홈 화면 실행, 화면 가장자리 여백, 오프라인 안내를 담당한다. | 비공개 자료를 캐시하지 않는다. 응답 코드와 전용 헤더로 서버를 확인한 뒤 원래 경로로 돌아간다. |
| 선택형 3D | `#office`에서 `office.js`와 검증된 로컬 Three.js를 불러온다. `web/office_scene.js`의 여섯 규칙 분석가와 COMMANDER가 차트와 같은 시점의 판단을 표시한다. | WebGL 중단 시 차트와 분석 근거를 계속 읽을 수 있어야 한다. 이전 신호를 최신으로 표시하지 않는다. |
| 기존 데스크톱 | `agents/dashboard_api_v28.py`는 별도 서버다. `/dashboard`는 `web/command_center.html`의 CSS 기반 2.5D 화면이며 `/office3d`는 `web/office_3d.html`과 CDN 의존성을 사용한다. | 기존 좌석 ID, `/api/v1/meeting/workflow-status`와 `/api/v1/meeting/transcript`의 실행 ID 대조를 보존한다. |

## 확인한 결과와 한계

- [분석 앱 CI](https://github.com/sojw29/space-bar-ai-trading/actions/runs/51331792667)에서 Chromium, 모바일 WebKit, 소프트웨어 WebGL이 통과했다. 로컬 모바일 WebKit 전체 검사는 동시 실행 중 MA 20 버튼이 12초 안에 안정화되지 않아 한 차례 실패했다. 제한 시간을 유지하고 단독 재실행해 통과했다. 고부하에서의 지연 원인은 미확정이다.
- 기본 브라우저 회귀 검사는 폭 320, 390, 768, 851, 1024, 1440px을 순회한다. 별도 갱신 지연 재현에서는 320~1440px 12종을 확인했다. 첫 응답 뒤 자동 재조회까지 Chromium 15.581초, 모바일 WebKit 15.810초가 걸렸다. 계정, 3D, 서비스 워커를 끈 상태에서 캡처한 응답을 재생한 단일 측정이다.
- 과거 CSV와 임시 프로필 8개로 로컬 HTTP 요청 1,544건을 600.6초간 처리했다. 같은 저장소로 앱과 서버를 다시 생성한 뒤 문서 및 모의 구독 상태를 확인했다. 실제 결제와 외부 서비스 과금은 없었다.
- **실물 iPhone의 Safari와 설치형 PWA는 미검증이다.** WebKit에서 터치, 회전, 안전 영역을 모의했다. 인증 게이트웨이를 거치는 설치, 화면 잠금·복귀, Wi-Fi와 셀룰러 전환, 실제 기기의 메모리와 발열, 서버 중단 중 작업 처리 여부는 추가 확인이 필요하다.

## 회귀 검사 재실행

저장소 루트에서 실행한다. 브라우저와 시스템 라이브러리 준비는 [분석 앱 검사 절차](analysis_workspace.md#checks)와 [CI 설정](../.github/workflows/analysis-workspace.yml)을 따른다. 테스트는 루프백 연결이 가능한 환경에서 순차 실행한다. WebGL에는 `web/e2e/package.json`에 고정한 Three.js 0.180.0이 필요하다.

```sh
set -e
export PYTHONPATH=.:tests
export THREE_DIR=web/e2e/node_modules/three
for script in web/analysis/*.js web/office_scene.js
do
  node --input-type=module --check < "$script"
done
python -m unittest test_paper_room_workspace test_paper_room_accounts \
  test_paper_room_evaluation test_paper_room_observation_log
python tests/analysis_browser.py
python tests/analysis_browser.py --mobile-webkit
python tests/analysis_office_browser.py
```

## 후속 통합의 합격 조건

- [ ] 홈·트레이딩룸·회의·모의투자·관리 하단 메뉴를 연결한다. 기존 링크와 `worker.js`의 복귀 경로까지 검증한다. 가로 회전과 키보드 표시 후에도 입력창, 회의 제어, 중지 버튼이 가려지지 않아야 한다.
- [ ] 3D를 끈 상태로 사용자 소집부터 질문, 중단·재개, 반박, 재투표, 회의록 내보내기까지 수행한다. 새로고침과 네트워크 복구 후 같은 회의와 마지막 처리 이벤트를 복원하고 중복 명령을 거부한다.
- [ ] `app.js`의 `refresh()`에서 차트 식별자가 같아도 새 회의 이벤트를 반영한다. 회의 변경이 기존 보고서, 열린 근거, 키보드 초점을 바꾸지 않는지 검사한다.
- [ ] 개인 대화와 지시를 공용 분석 응답에서 분리한다. 기존 `/api/sandbox`의 출처·세션 확인을 참고해 서버에서 소유자 권한을 검사한다. 로그와 캐시에 원문, 쿠키, 비밀값이 남지 않도록 한다.
- [ ] 15개 역할과 기존 일곱 좌석의 대응 관계를 명시한다. 실시간 업무 상태와 이동은 실제 이벤트가 있을 때만 표시한다. 미수신·만료·오류는 별도로 표시하고 그래픽 장애가 업무 처리를 막지 않는지 확인한다.
- [ ] 실물 iPhone에서 소유자 전용 HTTPS 접속, 설치, 세션 만료, 화면 잠금·복귀, 오프라인 후 재접속을 검증한다. iOS와 Safari 버전, 기기, 브랜치·커밋, 실패와 재시도 결과를 함께 기록한다.

## 2026-12-29 · 7인 분석가 데스크

이전 프리뷰의 보관본으로 Chromium 390×844 화면에서 기존 7개 책상을 직접 선택했다. 규칙 결과와 별개인 모델 미제공 표시를 재현했다. 별도 V28 서버에서는 기본 CSV 누락과 V244 헤더 오류를 각각 503으로 확인했다.

수정 후 Chromium과 WebKit에서 임시 계정을 만들고 7명 개별 분석, 전체 비교, 직접 질문, 회의 소집, 13개 발언, 추가 분석, 최종 의견 제출과 복구까지 실행했다. 최초 분석과 제출 후 기준 시각과 근거가 일치했다. 회의 도중과 제출 후 각각 새로고침하고 오프라인·온라인 이벤트를 보낸 후 기록을 다시 열었다. 모바일 세로 390×844, 320×688, 가로 844×390에서 본문과 기록의 가로 넘침을 검사했다.

WebKit에서 별도 루프백 서버의 **실제 Bybit 20시 55분 KST 마감 봉**으로도 같은 흐름을 통과했다. ATLAS 종가 48,277.7, 20봉 평균 48,343.725, 50봉 평균 48,523.23으로 하락이었다. 전체 회의는 합의 미달로 관망이었다. 실물 단말 및 사용자 개인 계정은 사용하지 않았다. 로컬 Chromium 소프트웨어 WebGL에서 7개 책상과 API의 직무·수치·판단·반론·위험·재검토 조건 대조도 통과했다.

재현 명령은 `PYTHONPATH=.:tests python tests/analysis_desk_browser.py`다. 이 명령은 외부 시세 없이 시험용 봉으로 검증한다. Chromium·WebKit과 Playwright 설치가 필요하다.

`27558de`에서 연구 탭을 추가한 뒤 Chromium과 모바일 WebKit에서 같은 7인 절차와 15개 전문 역할의 최초 의견 저장, 새로고침 후 재검산·검토를 실행했다. 선행 자료가 없는 과거 CSV 시험에서 연구 결론은 자료 부족이었다. 이것은 모의 계좌 연결이나 수익성 검증을 의미하지 않는다.

## 연구 회의와 장애 복구

- 21시 10분 KST 공개 시세에서 마지막 종가는 48,241.4 USDT였다. ATLAS와 PULSE의 하락 2표, 무방향 4표로 COMMANDER는 관망이었다. 연구팀은 관측 7명, 부분 확인 5명, 자료 부족 3명이었다. 이때의 결론은 이후 시세를 나타내지 않는다.
- WebKit에서 21시 15분과 21시 20분 KST의 실제 Bybit 응답을 별도 서버에서 순서대로 재생했다. 공통 199개 확정봉은 일치했다. 종가는 48,305.7에서 48,337.9 USDT로 변했다. CHART 질문, 정지, 새로고침, 재개, 새 봉 재분석, 재투표, 종료, 회의록 JSON까지 실행했다. 의견 11건에서 이전 ID와 새 근거가 연결됐다. 11명이 방향을 바꿨다는 의미는 아니다.
- [집중 검사](../tests/analysis_desk_browser.py)는 Playwright Chromium·모바일 WebKit에서 백테스트 응답 404, JSON은 유효하지만 내용이 바뀐 경우, 정상 응답 재수신을 확인한다. 장애를 주입한 페이지만 서비스 워커를 차단한다. 백테스트에 실패해도 분석가 지표를 확인할 수 있고, 과거 수익률 표시와 새 보고서 내보내기는 복구 전까지 차단된다.
- 직전 전체 WebKit 회귀 검사에서는 네트워크 복귀 뒤 새로고침 버튼 대기가 12초를 넘어 실패했다. 제한 시간을 변경하지 않고 재실행해 통과했다. 소프트웨어 WebGL 검사도 통과했다. 별도 320px Chromium에서 12건 질문과 한도 도달, 정지 중 내보내기를 확인했다. 실물 Safari와 장시간 통신망 전환은 미검증이다.

### 화면 회전 중 차트 검증

`cd3d268`에서 로컬 Chromium과 모바일 WebKit의 회의·장애 검사는 통과했지만 GitHub 분석 앱 검사에서는 모바일 화면에 `ResizeObserver loop completed with undelivered notifications`가 두 차례 발생했다. 전체 검사는 이 오류를 무시하지 않고 실패했다. 로컬 재현은 간헐적 오류의 단일 원인을 확정하지 못했다.

차트의 관찰 콜백 안에서 캔버스의 픽셀 크기와 지표 텍스트를 바로 변경하던 경로를 수정했다. 같은 프레임의 요청을 모아 다음 그리기 시점에 최종 크기를 읽는다. 회전 검사는 기존 [화면 크기 검사](../tests/analysis_viewport_browser.py)를 재사용하며 두 프레임 뒤 화면 폭과 차트의 실제 픽셀 크기를 대조한다. 페이지 오류가 하나라도 있으면 실패한다. 별도의 WebKit 점검은 가로·세로·좁은 화면을 36회 전환해 확인했다.

`a4ae456`에서 그리기를 지연한 수정만으로는 GitHub 회의 테스트의 WebKit 오류가 해소되지 않았다. 추가 시험에서 창 크기 변경 신호에만 의존할 경우 폭 320px 환경의 차트 표시 영역은 273×255인데 내부 이미지는 717×315인 사례도 관측했다. 최종 구현에서는 캔버스가 아닌 바깥 배치 영역을 관찰하고 필요한 경우에만 절대 위치 캔버스의 그림을 다시 그린다. 이 단계에서는 이동평균 라벨, 선택한 봉의 설명과 회의의 DOM을 수정하지 않는다. 고정한 봉을 유지한 채 동일 과거 자료로 모바일 WebKit 회전 검사를 10회 반복해 통과했다. [집중 검사](../tests/analysis_desk_browser.py)는 오류를 숨기지 않으며 발생 시 당시 검증 단계를 함께 출력한다.

## SHIELD 설정과 복구

[개인 데스크 검사](../tests/analysis_desk_browser.py)의 Chromium 데스크톱과 320×688 모바일 WebKit에서 다섯 한도와 소수점 입력, 긴급 정지, 이전 회의 검토 제한, 새로고침 복구, CSV 재개 차단, 새 회의 거래 중지를 확인했다. 일반 브라우저 회귀에는 실제 iPhone이 포함되지 않는다.

별도 390×844 모바일 WebKit과 Chromium에서 [21시 55분 확정봉 재생](PERFORMANCE_REPORT.md)을 실행했다. 두 브라우저 모두 비용 포함 한도 초과, 긴급 정지 복구, 재개 거부, 한도 조정 후 재개, 새 회의 관망을 보였다. 당시 원장 응답의 시각을 사용해 시험했으므로 이 화면의 동일한 기록 시각은 의도한 시험 조건이다. 실제 계좌, 사용자의 개인 설정, 운영 체결은 포함되지 않는다.

### 3D 분석가 제목 회귀

`aac5c69`에서 [GitHub의 3D 검사](https://github.com/sojw29/space-bar-ai-trading/actions/runs/52528535381)가 실패했다. 숨겨진 SHIELD 제목까지 기존 `.desk-heading b`로 검색되어 COMMANDER 담당 업무를 확인할 때 두 요소가 잡혔다. 위험 설정은 전용 `.risk-heading`을 사용하고 기존 분석가 제목 및 검사 조건은 유지했다. 화면 검사는 7개 책상의 이름과 업무, 원본 지표, 근거, 반론, 위험, 재검토 조건을 대조한다.

수정 후 로컬 Chromium 소프트웨어 WebGL에서 기존 7개 좌석 상세, 카메라 이동과 그래픽 컨텍스트 손실·복구를 모두 통과했다.

### 모바일 화면 회전 재발과 조치

`9b77202`의 [원격 검사](https://github.com/sojw29/space-bar-ai-trading/actions/runs/52529870028)에서 3D는 통과했으나 모바일 WebKit이 제출 회의 복구 단계에서 다시 ResizeObserver 알림 누락을 보고했다. 부모 영역 관찰만으로는 재발을 막지 못했다.

2D 차트의 크기 관찰을 제거했다. 화면과 시각적 뷰포트의 크기 변경, 페이지 복귀, 안전 영역 변경 시 두 프레임에 걸쳐 실제 픽셀 크기를 확인한다. 글꼴 로딩 등으로 별도 크기 변경 이벤트가 없는 경우에는 기존 1초 주기의 화면 갱신 때 크기를 확인한다. 표시 크기와 비트맵이 다를 때만 차트를 다시 그린다. 3D 렌더러는 별도다.

로컬 모바일 WebKit에서 기존 회전 30회, 가로 폭 851px을 유지한 채 좌우 안전 영역만 59px에서 44px로 바꾸는 검사를 포함해 5회 더 반복했다. 선택한 봉과 제어 요소, 실제 픽셀 크기, 페이지 오류 검사를 유지했다.

동일 수정에서 Chromium 데스크톱과 모바일 WebKit으로 기존 7인 회의, 저장한 회의의 새로고침과 회전, 15인 재투표 및 회의록 내보내기, 위험 한도와 정지 복구, CSV 재개 차단 검사를 통과했다.

## PHASE 7 · 개인 모의 원장

- [브라우저 검사](../tests/analysis_personal_browser.py)는 격리된 시험 계정과 합성 봉을 사용했다. Chromium 1320×880과 WebKit 320×688에서 지정가 접수·취소, 시장가 부분 체결, 정지 직전 체결 보전, 잔여 취소, 전량 보호 매도, 손익 표시, 다음 회의의 MEMORY와 오프라인 개인정보 제거를 확인했다. 데스크톱은 잔여 매수까지 체결했다. 모바일에서는 첫 체결 봉이 끝난 후 정지했다.
- 별도 390×844 모바일 WebKit에서 [10월 실제 보관 봉](PERFORMANCE_REPORT.md)을 시간순으로 재생했다. 3D를 켜지 않고 7인 최종 의견 → 매수 요청 → 새로고침 → 정산 → 매도 → 정산 → 재접속 → 다음 15인 회의까지 수행했다. 제출·체결·손실과 회의 인용을 대조했다. 실물 iPhone은 검증하지 않았다.
- [기존 데스크](../tests/analysis_desk_browser.py)와 [소프트웨어 WebGL](../tests/analysis_office_browser.py)도 별도 검사했다. 추가 모의 실행 중에도 공개 관측 원장은 별도로 유지된다.

저장소에서 개인 원장 전용 테스트를 실행한다. 브라우저는 기존 Playwright와 로컬 실행 환경이 필요하다.

```sh
PYTHONPATH=.:tests python -m unittest discover -s tests -p 'test_paper_room_personal*.py'
PYTHONPATH=.:tests python tests/analysis_personal_browser.py
```

별도 Chromium 320px 시험에서는 시험 계정의 노출 상한을 1%로 낮췄다. 7인 상승 결론 제출 후 SHIELD_VETO와 EXPOSURE_REJECTED가 화면의 공개 관측 원장 진입 비용 초과 사유와 일치했다. 모의 매수 버튼은 비활성 상태였다.

# SPACE BAR AI TRADING

## 비공개 트레이딩룸

[비공개 분석 앱](docs/analysis_workspace.md)에서 **분석가 회의 → 이름 → 상세 분석 · 질문**을 선택한다.
3D 룸에서는 책상 선택 후 같은 화면을 열 수 있다. COMMANDER는 최종 판단을 담당한다.
기존 6개 규칙 판단은 별도 AI 모델이 만료돼도 사용할 수 있다.

보관함이 활성화된 서버에서 체험 계정으로 로그인하면 개별·전체 분석, 질문, 회의 소집,
추가 분석과 최종 의견을 자동 저장한다. 질문은 80자 이내의 규칙 기반 처리이며 체험 기록은
계정 생성 7일 후 만료된다. 장기 보관을 지원하는 비공개 서버에서는 가입 전에
**새 연구 계정으로 90일간 기록 보관**을 선택할 수 있다. 새 로그인 코드는 한 번만 보인다.
기존 계정의 기록이나 기한은 바뀌지 않는다. [회의 절차](docs/MEETING_ENGINE.md)와
[검증 현황](docs/MASTER_PROGRESS.md)을 참고한다. 이 명령은 주문을 만들지 않는다.

**연구 → 15명 독립 분석 → 의견 검토**에서 별도 연구 회의를 시작한다. 담당자를 골라
근거를 묻거나 회의를 일시정지할 수 있다. 다음 확정봉이 들어오면 **새 봉 재분석 → 재투표**로
변경 사유를 비교한다. **회의록 JSON 저장**은 현재 회차와 질문을 개인 기기에 저장한다.

A local-first, read-only multi-agent crypto market **research prototype** with historical BTC 5-minute candles, a browser dashboard, and an optional Three.js 3D research office. **Not a live trading bot**: no broker orders, private exchange accounts, or demonstrated investment returns.

## Easy start on Windows (V58)

1. Install Python 3 with Tkinter support, then obtain this repository on your computer.
2. Make sure you have a **real** BTC 5-minute CSV with `timestamp,open,high,low,close,volume` columns and at least 55 contiguous, completed candles. Default path: `data/history/BTC_5m.csv`.
3. Double-click **`START_SPACE_BAR_WINDOWS.bat`**.
4. Choose the CSV using **Browse** (if necessary), then press **Start local research**.
5. Open **2.5D dashboard** or **3D office**. Use **Stop** or close the launcher window to stop the localhost server.

The server binds **only to `127.0.0.1:8765`**. A missing/invalid CSV or occupied port is reported rather than substituted with invented data. The 3D page requires WebGL and network access for a Three.js CDN asset; the 2.5D page is the fallback.

Alternative CLI: `python agents/dashboard_api_v28.py --history data/history/BTC_5m.csv --port 8765` (runs until Ctrl+C). For additional features or developer test workflows, see `reports/`.

**Research-only safety:** GET endpoints return historical analysis or explicitly opted-in public market observations; POST returns HTTP 405. V58's desktop launcher starts historical read-only mode only. No exchange API keys, account connectivity or real trades.

## Integrated paper research

The [paper room research screen](docs/paper_room.md) connects V26 votes,
a volume review and bounded next-open simulation to chronological cost
checks. It runs offline on a V244 BTCUSDT CSV. The initial strategy failed
the research screen and remains blocked for unattended paper operation.

## Private investment analysis workspace

[Open the setup and verification guide](docs/analysis_workspace.md) for
the Korean desktop and mobile workspace, local model review, five-minute
chart, public headlines and two cost scenarios. Its separate server
defaults to offline CSV research and loopback access.

To reuse the desktop collector's BTC file offline, run
`python -m agents.analysis_app --desktop-history data/history/BTC_5m.csv`
and open http://127.0.0.1:3000/. The workspace checks the entire file
and analyzes the latest 10,000 bars or all available bars if fewer.
It needs at least 2,016 completed five-minute bars.

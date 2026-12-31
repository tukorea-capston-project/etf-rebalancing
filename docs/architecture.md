# 시스템 아키텍처

시스템을 이루는 프로세스와 외부 시스템, 그 사이의 호출 관계, 작업 실행 방식을 정의합니다.
기기 배치와 네트워크(Tailscale, 포트, HTTPS)는 `docs/infra.md`, 각 도메인의 로직은 `docs/<도메인>.md`를 따릅니다.

## 구성 요소

![시스템 구성도](diagrams/system-architecture.drawio.svg)

편집 방법과 로고 출처는 아래 "다이어그램" 섹션에 있습니다.

| 구성 요소 | 역할 | 실행 위치 |
|---|---|---|
| CloudFront | HTTPS 종료(서비스 도메인), `/api/*`는 EC2로, 나머지는 S3로 전달 | AWS |
| S3 | 프론트엔드 빌드 결과(정적 파일) 저장 | AWS |
| 리버스 프록시 (Caddy) | CloudFront에서 온 `/api` 요청의 HTTPS 종료(오리진용 하위 도메인 인증서), API 서버로 전달 | EC2 (Docker) |
| API 서버 | 사용자 요청 처리. 인증, 전략 변환·확정, 백테스트 요청 접수와 결과 조회, 자격 증명 등록, 운용 시작·변경·종료, 모드 전환, 긴급 중지 | EC2 (Docker). 개발 때는 팀원 PC |
| 예약 작업 워커 | 예약 작업(수집, 국면 판단, 리밸런싱 계산, 주문) | **EC2에서만, 하나** (Docker) |
| 백테스트 워커 | 백테스트 대기열 처리 | **EC2에서만, 하나** (Docker) |
| PostgreSQL | 모든 상태 저장. API 서버와 워커는 DB로만 주고받습니다 | EC2 (Docker) |
| Ollama | 자연어 → 전략 변환(단순질문 답변 포함), 국면 지표용 뉴스 분위기 점수 | LLM PC |

- 이 문서에서 "워커"는 두 워커를 함께 가리킵니다. 하나만 가리킬 때는 "예약 작업 워커", "백테스트 워커"라고 씁니다.
- EC2의 리버스 프록시, API 서버, 두 워커, PostgreSQL은 Docker Compose(`deploy/compose.yaml`)로 한 번에 띄웁니다. 배포는 GitHub Actions가 합니다(`docs/infra.md`).
- API 서버와 워커는 같은 코드베이스(`backend/app/`)를 씁니다. 워커는 각 도메인의 `service.py` 함수를 부르기만 하고, 도메인 로직을 따로 갖지 않습니다.
- API 서버와 워커는 서로 직접 호출하지 않습니다. 백테스트 요청, 정지 상태, 주문 결과 등은 모두 DB를 거칩니다.

## 워커

### EC2에서만 실행하는 이유

팀원 PC의 API 서버도 서비스 DB에 붙습니다. 예약 작업을 API 서버 안에서 돌리면 팀원이 개발 서버를 켤 때마다 수집과 주문이 그 PC에서도 실행됩니다. 그러면 수집 이력이 꼬이고 호출 한도가 낭비되며, 같은 주문이 여러 번 나갈 수 있습니다. 그래서 예약 작업은 별도 워커 프로세스로 분리하고, 워커는 EC2에서만 실행합니다.

- API 서버는 예약 작업을 실행하지 않습니다.
- 진입점은 `backend/app/worker/`에 둡니다. 시각표와 대기열 처리만 두고 도메인 로직은 두지 않습니다.
- 시각은 한국 시간(KST) 기준입니다. EC2의 시스템 시간대와 관계없이 동작해야 합니다.
- 두 워커는 `WORKER_ENABLED=true`이거나, 팀원 PC의 테스트 DB·실제 시세 DB 포트에 붙을 때만 시작합니다. `deploy/compose.yaml`이 두 워커에만 이 값을 켭니다. 팀원 PC에서 서비스 DB를 대상으로 띄우면 바로 끝납니다.
- 예약 작업 워커는 시작할 때 DB 잠금(PostgreSQL advisory lock)을 잡습니다. 실수로 둘을 띄워도 하나만 일하고 나머지는 기다립니다.
- 스케줄 라이브러리는 쓰지 않습니다. 예약 작업 워커가 20초마다 시각표를 보고 지금 할 작업을 부르고, 작업마다 그날의 시도 횟수·끝난 시각·메시지를 DB(`job_run`)에 남깁니다. 상태가 모두 DB에 있어 언제 다시 떠도 이어서 합니다.
- 작업 하나가 실패해도 기록만 남기고 다른 작업은 계속합니다. 수집이 실패했다고 주문까지 멈추지 않게 하려는 것입니다.

### 두 워커로 나누는 이유

예약 작업 워커와 백테스트 워커를 따로 띄우고, 각각 EC2에서 하나씩만 실행합니다.

- 백테스트 한 번은 시뮬레이션을 25회 넘게 돌려(기본 3회, 견고성 표의 변형 22회, `docs/backtest.md`) 오래 걸립니다. 한 프로세스에서 돌리면 14:30 주문이나 16:00 계산이 밀리고, 백테스트가 죽으면 예약 작업도 함께 멈춥니다.
- 한 프로세스 안에서 스레드로 나누면 Python의 GIL 때문에 계산이 많은 백테스트가 예약 작업을 느리게 합니다.
- 프로세스를 나눠도 같은 EC2의 CPU를 함께 씁니다. 그래서 백테스트 워커의 CPU 사용량을 제한해 예약 작업 워커의 계산 시간을 지킵니다. 한 번에 작업 하나씩 돌리고, CPU는 1개까지 쓰며 우선순위를 낮춥니다(`deploy/compose.yaml`, 잠정).

### 놓친 작업과 재시작

EC2 중지, 워커 장애 등으로 예약 작업을 제 시각에 실행하지 못했으면, 예약 작업 워커가 다시 뜬 뒤 그 작업의 유효 시각 안이면 실행하고, 지났으면 아래 표대로 처리하고 기록과 알림을 남깁니다. 놓친 날짜를 몰아서 처리하지 않습니다. 지난 종가로 계산한 주문을 늦게 내는 것은 의미가 적고, 주문이 한꺼번에 몰리기 때문입니다.

| 작업 | 유효 시각 | 지났을 때 |
|---|---|---|
| 수집(아침·저녁, 뉴스) | 제한 없음 | 언제 다시 떠도 빠진 날짜를 이어서 받습니다. 발표 시각은 받은 시각과 가정 공개 시각 중 늦은 쪽으로 기록하므로(`docs/market-data.md`) 늦게 받아도 미래 정보가 섞이지 않습니다 |
| 국면 판단 | 그날 14:00(재시도 마감과 같음) | 그 판단을 건너뛰고 지금 국면을 유지합니다(`docs/macro.md` 국면 판단의 KRX 데이터가 들어오지 않을 때와 같음) |
| 리밸런싱 계산 | 다음 영업일 14:00 | 건너뛰지 않고, 다시 뜬 뒤 처음 맞는 계산 시각(16:00)의 영업일로 계산일을 넘겨 그날 종가로 계산합니다. 여러 계산일을 놓쳐도 한 번만 계산하고, 놓친 계산일과 그날 계산일의 종류 중 범위가 가장 넓은 것 하나를 씁니다(`docs/rebalancing.md` 같은 날 여러 종류가 겹칠 때). 운용 시작일·재개일·적립일 등을 놓쳐 빈 계좌나 입금된 돈이 다음 주기까지 현금으로 남지 않게 하려는 것입니다 |
| 주문 | 그날 15:15 | 미체결과 같이 다음 영업일 주문 시각에 다시 냅니다(`docs/trading.md` 주문 유형과 미체결) |

- 주문 도중에 다시 시작했을 때 같은 주문을 두 번 보내지 않는 방법은 `docs/trading.md` 주문 유형과 미체결을 따릅니다.
- 백테스트 워커가 다시 뜨면 "실행 중"으로 남은 작업을 처음부터 다시 실행합니다. 백테스트에는 유효 시각이 없습니다.

### 예약 작업

| 작업 | 시점 | 호출하는 로직 |
|---|---|---|
| 아침 수집: KRX 시세·VKOSPI, yfinance 미국 금리·지수 | 매 영업일 08:00부터 10분마다, 전 영업일 KRX 데이터가 들어올 때까지(14:00 마감) | `market_data` |
| 국면 판단(거시판단) | 아침 수집이 끝난 직후. 매 영업일 이벤트 판단을 하고, 전 영업일이 그 주 마지막 영업일이면 정기 판단도 합니다 | `macro`(`docs/macro.md`). 국면이 바뀌면 `portfolio`가 기준일을 계산일로 전체 리밸런싱을 계산 |
| 시작 비중·첫 목표 비중, 상장폐지 교체 ETF 계산 | 국면 판단 직후. 전 영업일이 운용 시작일이거나 상장폐지 상환금이 들어온 날인 사용자만 | `portfolio`, `strategy`(`docs/trading.md` 계산과 주문 시각) |
| 저녁 수집: ECOS, 금융투자협회 API, 금통위 결정문, 분배금 | 매일 18:00 | `market_data` |
| 뉴스 수집·채점 | 매시 정각(주말 포함) | `news`(수집), `macro`(채점) |
| 계산일 판정·리밸런싱 계산 | 계산일 장 마감 후 | `portfolio` |
| 주문, 체결 확인 | 계산일 다음 영업일 | `trading` |
| 분배금 입금 확인, 재투자(실전투자만) | `docs/trading.md` 주문 방식을 따름 | `trading`, `portfolio` |

- KRX ETF 일별매매정보는 **다음 영업일 오전 8시경**에 갱신된다고 알려져 있습니다. 공식 문서에서는 확인하지 못했고, 비공식 라이브러리 문서들이 같은 시각을 적고 있습니다.
- 그래서 계산일 장 마감 직후에는 그날 종가가 KRX 데이터에 아직 없습니다. 모의·실전투자의 계산일 종가 출처와 주문 시각은 `docs/trading.md`를 봅니다.
- 수집을 아침과 저녁으로 나누는 이유는, 출처마다 백테스트가 가정한 공개 시각(`docs/market-data.md` 국면 지표의 발표일) 뒤, 그리고 다음 판단 전에 받기 위해서입니다. 아침 판단 전에는 KRX와 미국 값만 공개돼 있다고 가정하므로 그것만 받습니다. ECOS·금융투자협회·결정문은 오후까지 공개되므로 저녁에 받습니다. 그러면 운용이 백테스트와 같은 날짜의 값으로 판단합니다.
- KRX 재시도는 14:00에 마감합니다. 국면 판단은 LLM 지표를 기다리지 않습니다(`docs/macro.md` LLM PC가 꺼져 있을 때). 국면이 바뀌었을 때 전체 리밸런싱을 다시 계산하고 14:30 이상 감지(`docs/trading.md` 계산과 주문 시각)를 하기 전까지 30분 여유를 둡니다. KRX 확인 한 번은 호출 몇 회라 하루 한도(`docs/market-data.md`)에 영향이 없습니다.
- 전 영업일이 그 주 마지막 영업일인지는 영업일 달력으로 판별합니다. 미래 휴장일은 `docs/market-data.md` 미래 영업일 달력을 따릅니다.

### 백테스트 대기열

백테스트는 전략 하나를 세 가지 방식(고정비중 운용, 거시판단 운용, LLM 지표를 뺀 거시판단 운용)으로 수천 영업일에 걸쳐 계산하므로 요청 안에서 끝내지 않습니다(`docs/backtest.md`).

1. API 서버가 요청을 DB의 백테스트 작업 테이블에 넣고 작업 ID를 바로 돌려줍니다.
2. 백테스트 워커가 대기 중인 작업을 가져와 실행하고, 결과를 DB에 저장합니다.
3. 프론트엔드는 작업 ID로 상태(대기, 실행 중, 완료, 실패)와 결과를 조회합니다.

- 결과는 DB에 남으므로 브라우저를 닫아도 잃지 않습니다.

## 요청 처리 방식

| 요청 | 방식 | 이유 |
|---|---|---|
| 자연어 → 전략 변환 | 동기 요청 + 타임아웃 | 빠진 값을 되묻는 대화형이라 사용자가 응답을 기다립니다 |
| 백테스트 | 대기열 + 상태 조회 | 계산이 길고 결과를 저장해야 합니다 |
| 그 밖의 조회·등록 | 동기 요청 | — |

- LLM 서버에 연결할 수 없거나 타임아웃이 나면 원인이 드러나는 오류를 돌려줍니다(`docs/infra.md`).
- 긴급 중지와 실전 → 모의 전환 때의 미체결 주문 취소는 API 서버가 요청 안에서 바로 합니다. 워커의 다음 차례를 기다리지 않고 멈추려는 것입니다. 그때 다 취소하지 못한 주문은 예약 작업 워커가 이어서 취소합니다.
- API 서버와 예약 작업 워커가 같은 사용자의 운용 상태를 동시에 바꾸지 않도록, 바꾸는 쪽이 그 사용자의 운용 행을 잠급니다.

## 다이어그램

실선은 확정된 내용, 점선은 아직 정하지 않은 내용입니다. 정하지 않은 내용의 상세는 각 기준 문서의 "미정"에 있습니다. 설계가 바뀌면 다이어그램도 함께 고칩니다.

### 시스템 구성도

그림은 위 "구성 요소" 섹션에 있습니다.

- 파일은 `docs/diagrams/system-architecture.drawio.svg`입니다. GitHub에서는 그림으로 보이고, draw.io에서 열면 그대로 편집할 수 있습니다.
- 편집: [app.diagrams.net](https://app.diagrams.net)(브라우저), VS Code의 Draw.io Integration 확장, 또는 draw.io 데스크톱 앱에서 엽니다. 저장할 때 형식을 `.drawio.svg`로 유지합니다.
- 로고는 파일 안에 포함되어 있습니다. 출처: 각 사의 공식 사이트(한국투자증권, KRX, Yahoo Finance, Ollama), Simple Icons(Tailscale), draw.io 내장 아이콘(AWS KMS·CloudFront·S3, GitHub), 팀 로고 모음(FastAPI, PostgreSQL, React, AWS EC2, Docker). 로고의 상표권은 각 사에 있습니다.

### 컴포넌트 관계도

`backend/app/`의 폴더가 서로 무엇을 부르는지 보여 줍니다. 화살표는 "부른다(의존한다)"는 뜻입니다.

```mermaid
flowchart TB
    FE["프론트엔드 (React)"] -->|"HTTPS /api"| routers

    subgraph ENTRY["진입점"]
        direction LR
        routers["API 서버 프로세스<br/>각 도메인 router.py"]
        worker["예약 작업 워커 (EC2에서 1개)<br/>worker/ 시각표"]
        btworker["백테스트 워커 (EC2에서 1개)<br/>worker/ 백테스트 대기열"]
    end

    subgraph DOM["도메인 로직: 각 폴더의 service.py (DB는 모두 core를 거쳐 PostgreSQL에 접근)"]
        auth["auth<br/>사용자 · 세션"]
        backtest["backtest<br/>시뮬레이션 · 성과 지표"]
        trading["trading<br/>KIS 주문 · 자격 증명<br/>모드 · 안전장치"]
        market["market_data<br/>시세 · 분배금 · 영업일"]
        macro["macro<br/>국면 판단 · 전환<br/>LLM 지표 채점"]
        news["news<br/>뉴스 수집"]
        portfolio["portfolio<br/>계산일 판정 · 리밸런싱<br/>주문 수량"]
        strategy["strategy<br/>자연어 → 전략<br/>스키마 · 버전"]
    end

    subgraph EXT["설정 파일 · 외부 시스템"]
        direction LR
        cfg[("backend/config/*.yaml<br/>투자 대상 선정 조건 · 분배금 보정")]
        ollama(["Ollama"])
        kis(["KIS Open API"])
        kms(["AWS KMS"])
        krx(["KRX Open API"])
        yf(["yfinance"])
        ecos(["한국은행 ECOS"])
        kofia(["공공데이터포털<br/>금융투자협회 통계"])
        bok(["한국은행<br/>금통위 결정문"])
        naver(["네이버 뉴스 API"])
    end

    routers --> auth
    routers --> strategy
    routers -->|"접수 · 결과 조회"| backtest
    routers -->|"자격 증명 · 모드 · 긴급 중지"| trading

    worker -->|"수집"| market
    worker -->|"계산"| portfolio
    worker -->|"주문"| trading
    btworker -->|"대기열 실행"| backtest
    worker -->|"국면 판단 · LLM 지표 채점"| macro
    worker -->|"수집"| news

    backtest --> portfolio
    backtest --> market
    backtest --> strategy
    backtest -->|"국면 판단"| macro
    portfolio --> strategy
    portfolio -->|"종가"| market
    portfolio -->|"보유 · 현금"| trading
    strategy -->|"투자 대상 선정 데이터"| market
    trading -->|"이상 감지"| strategy
    macro -->|"국면 전환"| portfolio
    macro -->|"국면 지표 읽기"| market
    macro -->|"종목 선택 탐색"| strategy
    macro --> ollama

    strategy --> ollama
    strategy --> cfg
    market --> cfg
    market --> krx
    market --> yf
    market --> ecos
    market --> kofia
    market --> bok
    news --> naver
    trading --> kis
    trading --> kms
```

### 시퀀스: 자연어 → 전략 변환

```mermaid
sequenceDiagram
    autonumber
    actor U as 사용자
    participant FE as 프론트엔드
    participant API as API 서버<br/>(strategy)
    participant LLM as Ollama<br/>(LLM PC)
    participant DB as PostgreSQL

    U->>FE: 자연어로 전략 입력
    FE->>API: 변환 요청 (세션 쿠키)
    API->>API: 세션 확인
    API->>LLM: 1단계: 입력 + 요청 종류 목록 (타임아웃)
    LLM-->>API: 요청 종류 · 범위밖 부분
    opt 요청 종류에 포트폴리오생성·수정이 있음
        API->>LLM: 2단계: 입력 + 칸 스키마 + 지금까지 채운 칸 (타임아웃)
        LLM-->>API: 구조화된 출력
    end
    API->>API: Pydantic 스키마 검증 · 투자 대상 확인

    opt 요청 종류에 단순질문이 있음
        FE->>API: 질문 (전략 초안을 받은 뒤 따로)
        API->>API: 경제 사전 조회
        API->>LLM: 질문 + 사전 내용 (타임아웃)
        LLM-->>API: 답변 문장
        API-->>FE: 답변. LLM을 쓸 수 없으면 사전 글 그대로
    end

    loop 빠진 값이 있는 동안
        API-->>FE: 되묻기 + 선택지 3개 정도
        U->>FE: 답변
        FE->>API: 답변 전달
        API->>LLM: 답변 + 칸 스키마 + 지금까지 채운 칸 + 직전 질문
        LLM-->>API: 구조화된 출력
        API->>API: 스키마 검증
    end

    alt 스키마로 표현할 수 없는 요청
        API-->>FE: 근사치 + 원래 요청과 다른 점 표시
    else 표현 가능
        API-->>FE: 전략 초안
    end

    U->>FE: 확인
    FE->>API: 확정 요청
    API->>DB: 전략 저장 (첫 버전)
    API-->>FE: 확정 완료

    Note over API,LLM: 연결 실패·타임아웃이면 "LLM 서버에 연결할 수 없음"을 돌려줌
```

### 시퀀스: 일일 자동 운용 (예약 작업 워커)

```mermaid
sequenceDiagram
    autonumber
    participant W as 예약 작업 워커 (EC2)
    participant DB as PostgreSQL
    participant KRX as KRX Open API
    participant YF as yfinance
    participant KMS as AWS KMS
    participant KIS as KIS Open API
    participant N as 알림<br/>(이메일)

    rect rgb(238, 244, 252)
        Note over W,YF: 아침 수집 (market_data) · 매 영업일 08:00부터, 전 영업일 KRX 데이터가 들어올 때까지(14:00 마감)
        W->>KRX: 미수집·실패 날짜의 ETF 일별매매정보 · VKOSPI
        KRX-->>W: 전체 ETF 시세 · VKOSPI
        W->>YF: 미국 금리 · 지수
        YF-->>W: 미국 금리 · 지수
        W->>DB: 시세 · 국면 지표 · 수집 이력 저장
    end

    rect rgb(244, 240, 252)
        Note over W,N: 국면 판단 (macro) · 아침 수집 직후 · 매 영업일 이벤트 판단, 전 영업일이 그 주 마지막 영업일이면 정기 판단도
        W->>DB: 기준일 이하이고 판단 전에 발표된 국면 지표 조회
        W->>W: 축 점수 · 국면 판단
        opt 국면이 바뀜
            W->>W: 묶음별 ETF 선택 · 새 현재 목표 비중(이전 비중 물려받기)
            W->>W: 기준일을 계산일로 전체 리밸런싱 계산 (portfolio)
            W->>DB: 전환 이력 · 주문 계획 저장
            W-)N: 국면 전환 알림 ("오늘 주문할 내용")
        end
        opt 전 영업일이 운용 시작일·상장폐지 교체일인 사용자
            W->>W: 그날 데이터로 시작 비중·첫 목표 비중, 교체 ETF 계산 · 전체 리밸런싱 (portfolio)
        end
        W->>W: 전 영업일 계산에 쓴 KIS 종가가 KRX 종가와 다르면 다시 계산 (trading)
    end

    rect rgb(252, 244, 236)
        Note over W,N: 주문 (trading) · 계산일 다음 영업일 14:30~15:15 · 정지 상태인 사용자는 건너뜀
        W->>DB: 주문 계획 · 자격 증명(암호문) 조회
        W->>KMS: 자격 증명 복호화
        W->>KIS: 잔고 조회 (접근 토큰 캐시 사용)
        W->>W: 이상 감지 · 실전이면 서버 스위치 확인
        alt 이상 감지 또는 서버 스위치 꺼짐
            W->>DB: 정지 상태와 사유 기록 (주문은 하나도 보내지 않음)
            W-)N: 정지 알림
        else 통과
            W->>KIS: 매도 주문
            W->>KIS: 매수 주문
            W->>KIS: 체결 확인
            W->>DB: 주문 · 체결 결과 저장
            W-)N: 주문 결과 알림
        end
    end

    rect rgb(240, 248, 240)
        Note over W,KIS: 리밸런싱 계산 (portfolio) · 계산일 16:00
        W->>DB: 사용자별 운용 전략 · 보유 현황 조회
        W->>W: 계산일 판정
        opt 계산일
            W->>KIS: 그날 종가 조회 (KRX 데이터는 다음 영업일 아침에 들어옴)
            W->>W: 목표 금액 · 주문 수량 계산
            W->>DB: 주문 계획 저장
        end
    end

    rect rgb(238, 244, 252)
        Note over W,YF: 저녁 수집 (market_data) · 매일 18:00
        W->>YF: 대상 ETF 분배금 전체 이력
        YF-->>W: 분배금
        W->>W: ECOS · 금융투자협회 통계 · 금통위 결정문 수집
        W->>DB: 분배금(보정 YAML 적용) · 국면 지표 저장
    end
```

- 뉴스 수집·채점(매시 정각)과 분배금 입금 확인은 그림에서 뺐습니다. 시각은 위 "예약 작업" 표를 봅니다.

## 미정

- 아직 구현하지 않은 예약 작업: 뉴스 수집·채점(`docs/macro.md` 미정), 분배금 입금 확인·재투자, 상장폐지 상환 처리
- 백테스트 워커의 CPU 제한 값(잠정 1개)
- LLM 호출 타임아웃 값 (CloudFront 오리진 응답 타임아웃 30초보다 짧아야 합니다, `docs/infra.md`)
- 자연어 → 전략 변환의 응답 방식. 해석을 두 단계로 불러 30초를 넘을 수 있습니다(단순질문의 답변은 요청을 나눠 받습니다). 스트리밍과 비동기(작업 ID를 돌려주고 결과를 조회) 두 방식을 설계해 보고 정합니다. 비동기는 API 서버에 백그라운드 작업을 두지 않는 규칙에 맞춰 처리 위치를 정해야 합니다
- ERD: 테이블 구조(전략 Pydantic 모델 #10, 각 도메인 `models.py`)가 정해진 뒤 그립니다

# 콜드체인 서버 · 배송 대시보드 (서버팀)

산업의료원 콜드체인 프로젝트의 서버 파트입니다. 로거(CC400)가 기록한 온도를 게이트웨이가 MQTT로 보내면, 서버가 검증해 DB에 저장하고 웹 대시보드에서 송장별로 보여 줍니다.

```
로거 ──BLE──▶ 게이트웨이 ──MQTT(TLS 8883)──▶ Mosquitto ─▶ ingest ─▶ RDS(PostgreSQL) ◀─▶ 대시보드 ◀─▶ 담당자
                    ◀──────── ACK · 송장 배정 명령 ────────┘
```

| 구성 요소 | 기술 | 실행 위치 |
| --- | --- | --- |
| MQTT 브로커 | Mosquitto (Docker) | AWS EC2 |
| ingest (수신·검증·저장·ACK) | Python 3.12, paho-mqtt, psycopg2 | AWS EC2 (Docker) |
| DB | PostgreSQL | AWS RDS |
| 대시보드 | FastAPI, uvicorn, HTML/JS | 운영 PC (기본 `127.0.0.1:8000`) |
| 백업 | `db_backup.py` + pg_dump | 운영 PC (Windows 작업 스케줄러, 10분) |

## 문서

| 문서 | 대상 | 내용 |
| --- | --- | --- |
| [개발자 매뉴얼](docs/03_서버팀_개발자_매뉴얼.pdf) | 이어받는 개발자 | 구성도, 폴더·파일 구조, MQTT 메시지 형식, DB 테이블, 상태값, 설치 방법, 남은 과제 |
| [사용자 매뉴얼](docs/02_서버팀_사용자_매뉴얼.pdf) | 출고·입고·운영 담당자 | 화면 구성, 송장 생성·출하, 입고·온도 확인, 출하증명서, 로거 재사용, 문제 해결 |
| [제품 카탈로그](docs/01_서버팀_제품_카탈로그.pdf) | 전체 | 서비스 기능과 운영 사양 요약 |

## 폴더 구조

```
.
├─ README.md
├─ broker/              # docker-compose.yml, mosquitto.conf
├─ server/
│  ├─ ingest/           # MQTT 수신·검증·DB 저장 (Dockerfile 포함)
│  ├─ dashboard/        # FastAPI 서버, 화면, 출하증명서, 백업 스크립트
│  └─ schema/           # 테이블 생성 SQL (이름 순서대로 실행)
├─ examples/            # 장비·계정 없이 실행하는 예제
├─ 연동_예시/            # 서버↔게이트웨이 메시지 규약과 JSON 예시
├─ docs/                # 매뉴얼·카탈로그 PDF
└─ .env.example         # 환경 변수 목록 (값은 비워 둠)
```

## 빠른 시작: 예제로 확인하기

Python 3만 있으면 됩니다. 서버의 배치 해석 코드를 150건 CSV와 비교합니다.

```bash
cd examples
python demo.py        # Windows에서 python이 안 되면: py demo.py
```

정상이면 아래 두 줄이 출력됩니다.

```
PASS | batches 73 + 73 + 4 | 150 records match
PASS | repeated batch hashes match | unsynced accepted | bad range rejected
```

## 설치 순서 요약

자세한 명령은 개발자 매뉴얼 8장을 따르세요.

1. **RDS 만들기**: PostgreSQL 프리 티어, 퍼블릭 액세스 끔, 5432 포트는 EC2 보안 그룹에서만 허용
2. **테이블 만들기**: DB 역할(`cc400_aws_ingest`, `cc400_aws_dashboard`)을 먼저 만들고 `server/schema/`의 SQL을 이름 순서대로 실행
3. **EC2 준비**: Ubuntu, 보안 그룹 22(내 IP)·8883(게이트웨이), Docker 설치, TLS 인증서(CA·서버·클라이언트) 준비
4. **브로커·ingest 실행**: `.env.example`을 `.env`로 복사해 값 채우기 → `cd broker && docker compose up -d --build`
5. **대시보드 실행**: `cd server/dashboard && pip install -r requirements.txt` → DB 접속 정보 저장 → `uvicorn app:app --host 127.0.0.1 --port 8000` → `http://127.0.0.1:8000/dashboard/`

## 주요 환경 변수 (ingest)

| 이름 | 기본값 | 설명 |
| --- | --- | --- |
| `DB_DSN` | (필수) | RDS 접속 문자열 |
| `MQTT_HOST` / `MQTT_PORT` | `mosquitto` / `8883` | 브로커 주소와 포트 |
| `CERT_DIR` | `/certs` | `ca.crt`, `ingest.crt`, `ingest.key` 위치 |
| `COMMANDS_ENABLED` | `false` | 송장 배정 명령 기능 켜기 |
| `AUTO_ARRIVAL_ENABLED` | `false` | 게이트웨이 입고 보고로 송장 상태 변경 |

전체 목록은 개발자 매뉴얼 4장에 있습니다.

## 보안 주의

다음 파일은 **절대 커밋하지 마세요.** `.gitignore`에 들어 있어야 합니다.

```gitignore
.env
*.key
*.pem
certs/
server/dashboard/runtime/
server/dashboard/backups/
```

## 남은 과제

이어받을 사람이 추가하거나 고치면 좋은 부분입니다. 자세한 내용은 개발자 매뉴얼 9장을 보세요.

- [ ] 실제 운영 중인 `docker-compose.yml`, `mosquitto.conf`, `.env.example` 정리
- [ ] 대시보드 로그인 또는 접근 제한
- [ ] 관리자용·열람용 화면 분리
- [ ] 백업을 운영 PC 예약 작업에서 RDS 자동 백업으로 전환
- [ ] 묶음 안 순번을 1번부터 표시
- [ ] DB 접속 정보 저장 방식을 Windows 전용에서 환경 변수 등으로 바꿔 EC2에서도 대시보드 실행
- [ ] 송장 종료(COMPLETED)·취소(CANCELLED) 처리 화면

## 관련 저장소

- 로거 펌웨어: [SPAL2025/CC300_Logger](https://github.com/SPAL2025/CC300_Logger)
- 게이트웨이(허브): [게이트웨이팀 저장소 주소]

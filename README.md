# 콜드체인 서버 · 배송 대시보드 (서버팀)

산업의료원 콜드체인 프로젝트의 서버 코드입니다. 허브가 보낸 측정 배치를 PostgreSQL에 저장하고, 담당자는 웹에서 송장 생성부터 로거 배정, 입고 확인, 온도 이력 조회와 출하증명서 발행까지 처리합니다.
> 이 저장소의 "허브"는 매뉴얼 문서의 "게이트웨이"와 같은 장치입니다.

```text
로거 ──BLE──▶ 허브 ──MQTT / mTLS 8883──▶ Mosquitto ──▶ ingest ──▶ RDS PostgreSQL
                ◀── 저장 ACK · 배정 명령 ───┘           ▲              ▲
                                                      └── 명령 테이블 ┘
담당자 ──HTTPS 443──▶ Caddy ──▶ FastAPI 대시보드 ────────────────────────┘
백업 PC ──pg_dump──▶ RDS      PC에 보관 · 로컬 시험 복원 ──SSH로 결과 요약──▶ EC2
```

| 구성 요소 | 실행 위치와 역할 |
| --- | --- |
| 브로커 | EC2의 Mosquitto 컨테이너. 인증서와 ACL로 허브와 ingest의 발행·구독 범위 제한 |
| ingest | EC2의 Python 컨테이너. 수신 검증, 저장, ACK, 배정 재전송, 출하·입고 보고 처리 |
| 운영 DB | AWS RDS PostgreSQL. 백업에서 확인한 엔진 버전은 18.3 |
| 대시보드 | EC2의 Caddy와 FastAPI. 담당자는 안내받은 HTTPS 주소의 `/dashboard/`에 로그인 |
| 배정 해제 | 대시보드와 Unix 소켓으로 통신하는 별도 작업 프로세스. 해제 직전에 조건을 재검사 |
| 별도 DB 백업 | Windows 작업 스케줄러에서 10분마다 실행. 백업 파일은 PC에, 요약은 EC2에 보관 |

## 처음 확인할 때

장비·인증서·계정 없이 아래 예제를 실행할 수 있습니다. 수업용 데이터 150건을 73건, 73건, 4건으로 나눠 디코딩한 뒤 원본 CSV와 비교합니다.

```bash
python examples/demo.py
```

```text
PASS | batches 73 + 73 + 4 | 150 records match
PASS | repeated batch hashes match | unsynced accepted | bad range rejected
```

이 예제는 오프라인 디코딩과 해시를 확인합니다. 실제 DB 저장은 `server/ingest/ingest.py`의 `store()`가 수행합니다.

## 폴더 구조

```text
broker/
  docker-compose.yml              # EC2의 compose.yaml에 해당하는 브로커 단독 구성
  config/mosquitto.conf           # TLS 리스너, 인증·영속 저장
  config/acl                      # 인증서 사용자별 MQTT 권한
server/
  ingest/                         # 수신·저장·ACK, Dockerfile, compose.aws.yml
  dashboard/                      # FastAPI, 웹 화면, 증명서, 배정 해제, PC 백업
    run_tools/                    # 운영·상태 전송·프로필 등록 도구
  schema/
    01_base_tables.sql            # device, shipment, sensor_data 및 시퀀스·제약
    02_service_tables.sql         # 운영 테이블 10개와 인덱스·외래키
    03_permissions.sql            # ingest, 대시보드, 백업 읽기 역할에 부여할 권한
    history/                      # 기존 증분 변경 이력. 신규 설치에서 실행하지 않음
examples/                         # 오프라인 검증 코드와 수업용 CSV
연동_예시/                        # 메시지 규약과 배정·응답 JSON
docs/                             # 카탈로그, 사용자·개발자 매뉴얼, 운영 가이드
```

## 설치와 운영

- [개발자용 배포·백업 안내](docs/운영_가이드.md)
- [허브 메시지와 ACK 규약](연동_예시/연동규약.txt)
- [사용자·개발자 매뉴얼 보완 자료](docs/서버팀_매뉴얼_보완.pdf)
- [제품 카탈로그](docs/01_서버팀_제품_카탈로그.pdf)
- [사용자 매뉴얼](docs/02_서버팀_사용자_매뉴얼.pdf)
- [개발자 매뉴얼](docs/03_서버팀_개발자_매뉴얼.pdf)

기본 테이블과 추가 테이블 SQL은 **신규 빈 DB 전용**입니다. 기존 운영 DB에 재실행하지 마세요. 서버의 세 컨테이너 구성은 각각 별도로 시작합니다. `broker/`에서 Compose를 실행하면 브로커만 기동합니다.

## 데이터 처리 기준

- 로거 ID는 MQTT의 `node_id`입니다. 서버는 허브 ID와 로거 ID로 상태를 구분합니다.
- 같은 `(hub_id, batch_id)`가 다시 오면 기록과 시간 정보의 해시를 비교합니다. 일치하면 수신 횟수를 반영하고 ACK를 다시 보냅니다. 내용이 바뀌면 충돌로 처리합니다.
- 원본은 `ingest_batch`와 `ingest_record`에 보존합니다. 시각을 신뢰할 수 없으면 임의의 측정 시각을 만들지 않습니다. 배송에 반영할 때 `sensor_data`의 장치·배송·순번 조합으로 중복을 방지합니다.
- `returning`은 입고가 시작됐다는 보고입니다. 실제 기록의 완결성은 별도로 확인합니다. 배정 해제와 배송·온도 기록 삭제는 서로 다른 작업입니다.

## 공개 범위

운영 환경 파일, 비밀번호, 인증서, 키, 실DB 덤프, 작업 로그, 계정별 접속 정보는 제외했습니다. 공개본에는 다른 환경에서 다시 설정할 수 있도록 호스트·경로·프로필을 조정한 부분이 있습니다. 실서버 접근 정보는 운영 책임자에게 별도로 받으세요.

로거 펌웨어는 [SPAL2025/CC300_Logger](https://github.com/SPAL2025/CC300_Logger)를 참고하세요.

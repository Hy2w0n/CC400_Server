from contextlib import closing
from datetime import date, datetime, time, timedelta
import logging
import math
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, HTMLResponse
from psycopg2 import Error as DatabaseError

from database import get_connection
from backup_status import read_backup_status
from shipment_certificate import load_certificate, render_certificate
from certificate_form import editor_page
from certificate_archive import router as certificate_archive_router
from ingest_status import router as ingest_status_router
from logger_status import router as logger_status_router
from shipment_create import router as shipment_create_router
from shipment_assignment import router as shipment_assignment_router
from shipment_arrival import router as shipment_arrival_router


logger = logging.getLogger(__name__)


# --------------------------------------------------
# FastAPI 생성
# --------------------------------------------------

app = FastAPI()
app.include_router(certificate_archive_router)
app.include_router(ingest_status_router)
app.include_router(logger_status_router)
app.include_router(shipment_create_router)
app.include_router(shipment_assignment_router)
app.include_router(shipment_arrival_router)


# HTML 화면과 공개 화면 자산만 제공합니다.
@app.get("/dashboard/", include_in_schema=False)
def dashboard_page():
    return FileResponse(Path(__file__).resolve().parent / "index.html")


@app.get("/dashboard/style.css", include_in_schema=False)
def dashboard_styles():
    return FileResponse(Path(__file__).resolve().parent / "style.css", media_type="text/css")


@app.get("/dashboard/dashboard.js", include_in_schema=False)
def dashboard_script():
    return FileResponse(Path(__file__).resolve().parent / "dashboard.js", media_type="text/javascript")


# --------------------------------------------------
# CORS 설정
# --------------------------------------------------

app.add_middleware(
    CORSMiddleware,
    allow_origins=[],  # The dashboard and API share one origin behind Caddy.
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# --------------------------------------------------
# 서버 확인
# --------------------------------------------------

@app.get("/")
def home():

    return {
        "message": "Cold Chain Server"
    }


# --------------------------------------------------
# 현재 온도
# --------------------------------------------------

@app.get("/api/current")
def current_temperature(shipment_id: str | None = None):

    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute("""
        SELECT
            device_id,
            temperature,
            state,
            received_at
        FROM sensor_data
        WHERE (%s IS NULL OR shipment_id = %s)
        ORDER BY received_at DESC NULLS LAST, data_id DESC
        LIMIT 1;
    """, (shipment_id, shipment_id))

    row = cursor.fetchone()

    cursor.close()
    connection.close()

    if row is None:

        return {
            "message": "저장된 센서 데이터가 없습니다."
        }

    return {
        "device_id": row[0],
        "temperature": float(row[1]),
        "state": row[2],
        "last_seen": row[3].strftime(
            "%Y-%m-%d %H:%M:%S"
        )
    }

# --------------------------------------------------
# 출하별 온도 통계
# --------------------------------------------------

@app.get("/api/statistics/{shipment_id}")
def temperature_statistics(shipment_id: str):

    connection = get_connection()
    cursor = connection.cursor()


    # --------------------------------------------------
    # 1. Shipment의 허용 온도 가져오기
    # --------------------------------------------------

    cursor.execute("""
        SELECT
            min_temp,
            max_temp
        FROM shipment
        WHERE shipment_id = %s;
    """, (shipment_id,))


    shipment_row = cursor.fetchone()


    if shipment_row is None:

        cursor.close()
        connection.close()

        return {
            "message": "Shipment를 찾을 수 없습니다."
        }


    allowed_min = shipment_row[0]
    allowed_max = shipment_row[1]


    # --------------------------------------------------
    # 2. 해당 Shipment의 온도 통계 계산
    # --------------------------------------------------

    cursor.execute("""
        SELECT
            MIN(temperature),
            MAX(temperature),
            AVG(temperature)
        FROM sensor_data
        WHERE shipment_id = %s;
    """, (shipment_id,))


    stats_row = cursor.fetchone()


    if stats_row is None or stats_row[0] is None:

        cursor.close()
        connection.close()

        return {
            "message": "해당 Shipment의 센서 데이터가 없습니다."
        }


    # --------------------------------------------------
    # 3. 허용 온도 이탈 Record 개수 계산
    # --------------------------------------------------

    cursor.execute("""
        SELECT
            COUNT(*)
        FROM sensor_data
        WHERE shipment_id = %s
        AND (
            temperature < %s
            OR temperature > %s
        );
    """, (
        shipment_id,
        allowed_min,
        allowed_max
    ))


    excursion_row = cursor.fetchone()


    cursor.close()
    connection.close()


    # --------------------------------------------------
    # 4. 결과 반환
    # --------------------------------------------------

    return {
        "min": round(float(stats_row[0]), 1),
        "max": round(float(stats_row[1]), 1),
        "avg": round(float(stats_row[2]), 1),
        "excursion_count": excursion_row[0] if allowed_min is not None and allowed_max is not None and allowed_min <= allowed_max else None,
        "allowed_min": float(allowed_min) if allowed_min is not None else None,
        "allowed_max": float(allowed_max) if allowed_max is not None else None
    }

# --------------------------------------------------
# 온도 이력
# --------------------------------------------------

@app.get("/api/history")
def temperature_history(shipment_id: str = "SHIP-001"):

    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute("""
        SELECT
            measured_at,
            temperature
        FROM sensor_data
        WHERE shipment_id = %s
        ORDER BY measured_at ASC, data_id ASC;
    """, (shipment_id,))

    rows = cursor.fetchall()

    cursor.close()
    connection.close()

    result = []

    for row in rows:

        result.append(
            {
                "time": row[0].strftime(
                    "%Y-%m-%d %H:%M:%S"
                ),
                "temperature": float(row[1])
            }
        )

    return result


# --------------------------------------------------
# Device 정보
# --------------------------------------------------

@app.get("/api/device/{device_id}")
def get_device(device_id: str):

    connection = get_connection()
    cursor = connection.cursor()

    # Device 기본 정보 가져오기
    cursor.execute("""
        SELECT
            device_id,
            serial_number,
            firmware_version,
            battery,
            status
        FROM device
        WHERE device_id = %s;
    """, (device_id,))

    device_row = cursor.fetchone()

    if device_row is None:

        cursor.close()
        connection.close()

        return {
            "message": "Device를 찾을 수 없습니다."
        }


    # 해당 Device의 가장 최근 데이터 수신시간 가져오기
    cursor.execute("""
        SELECT
            MAX(received_at)
        FROM sensor_data
        WHERE device_id = %s;
    """, (device_id,))

    last_seen_row = cursor.fetchone()

    cursor.close()
    connection.close()


    # --------------------------------------------------
    # 마지막 수신시간 확인
    # --------------------------------------------------

    last_seen = last_seen_row[0]


    # --------------------------------------------------
    # ONLINE / OFFLINE 판단
    # --------------------------------------------------

    if last_seen is None:

        status = "OFFLINE"
        last_seen_text = "-"

    else:

        last_seen_text = last_seen.strftime(
            "%Y-%m-%d %H:%M:%S"
        )

        current_time = datetime.now()

        time_difference = (
            current_time - last_seen
        )

        if time_difference <= timedelta(minutes=1):

            status = "ONLINE"

        else:

            status = "OFFLINE"


    # --------------------------------------------------
    # 결과 반환
    # --------------------------------------------------

    if device_row[4] == "DISCOVERED":
        status = "UNKNOWN"
    return {
        "device_id": device_row[0],
        "serial_number": device_row[1],
        "firmware_version": device_row[2],
        "battery": device_row[3],
        "last_seen": last_seen_text,
        "status": status
    }

# --------------------------------------------------
# Shipment 정보
# --------------------------------------------------

@app.get("/api/shipment/{shipment_id}")
def get_shipment(shipment_id: str):

    connection = get_connection()
    cursor = connection.cursor()

    cursor.execute("""
        SELECT
            shipment_id,
            tracking_number,
            product_name,
            min_temp,
            max_temp,
            origin,
            destination,
            started_at,
            ended_at,
            status

        FROM shipment

        WHERE shipment_id = %s;
    """, (shipment_id,))

    row = cursor.fetchone()

    cursor.close()
    connection.close()


    if row is None:

        return {
            "message": "Shipment를 찾을 수 없습니다."
        }


    return {
        "shipment_id": row[0],
        "tracking_number": row[1],
        "product_name": row[2],
        "min_temp": row[3],
        "max_temp": row[4],
        "origin": row[5],
        "destination": row[6],

        "started_at":
            row[7].strftime("%Y-%m-%d %H:%M:%S")
            if row[7] is not None
            else "-",

        "ended_at":
            row[8].strftime("%Y-%m-%d %H:%M:%S")
            if row[8] is not None
            else "-",

        "status": row[9]
    }

# --------------------------------------------------
# 온도 이탈 Event / 누적 이탈시간 / 현재 상태
# --------------------------------------------------

@app.get("/api/excursions/{shipment_id}")
def get_excursion_summary(shipment_id: str):

    connection = get_connection()
    cursor = connection.cursor()


    # --------------------------------------------------
    # 1. Shipment의 허용 온도 가져오기
    # --------------------------------------------------

    cursor.execute("""
        SELECT
            min_temp,
            max_temp
        FROM shipment
        WHERE shipment_id = %s;
    """, (shipment_id,))

    shipment_row = cursor.fetchone()


    if shipment_row is None:

        cursor.close()
        connection.close()

        return {
            "message": "Shipment를 찾을 수 없습니다."
        }


    if shipment_row[0] is None or shipment_row[1] is None or shipment_row[0] > shipment_row[1]:
        cursor.close()
        connection.close()
        return {"event_count": None, "total_minutes": None, "current_state": "LIMITS_UNSET", "current_excursion_minutes": None}
    allowed_min = float(shipment_row[0])
    allowed_max = float(shipment_row[1])


    # --------------------------------------------------
    # 2. 센서 데이터를 시간순으로 가져오기
    # --------------------------------------------------

    cursor.execute("""
        SELECT
            measured_at,
            received_at,
            temperature
        FROM sensor_data
        WHERE shipment_id = %s
        ORDER BY measured_at ASC;
    """, (shipment_id,))

    rows = cursor.fetchall()


    cursor.close()
    connection.close()


    if len(rows) == 0:

        return {
            "event_count": 0,
            "total_minutes": 0,
            "current_state": "NO_DATA",
            "current_excursion_minutes": 0
        }


    # --------------------------------------------------
    # 3. 이탈 Event 계산
    # --------------------------------------------------

    event_count = 0

    completed_excursion_seconds = 0

    in_excursion = False

    excursion_start = None


    for measured_at, received_at, temperature in rows:

        temperature = float(temperature)


        is_excursion = (
            temperature < allowed_min
            or temperature > allowed_max
        )


        # 정상 → 이탈
        if is_excursion and not in_excursion:

            event_count += 1

            in_excursion = True

            excursion_start = measured_at


        # 이탈 → 정상 복귀
        elif not is_excursion and in_excursion:

            excursion_end = measured_at

            duration = (
                excursion_end - excursion_start
            )

            completed_excursion_seconds += (
                duration.total_seconds()
            )

            in_excursion = False

            excursion_start = None


    # --------------------------------------------------
    # 4. 마지막 데이터 확인
    # --------------------------------------------------

    last_measured_at = rows[-1][0]

    last_received_at = rows[-1][1]

    current_time = datetime.now()


    time_since_last_receive = (
        current_time - last_received_at
    )


    # 최근 1분 이내 데이터가 들어왔다면 통신 중이라고 판단
    device_online = (
        time_since_last_receive
        <= timedelta(minutes=1)
    )


    current_excursion_seconds = 0


    # --------------------------------------------------
    # 5. 현재 상태 판단
    # --------------------------------------------------

    if not device_online:

        current_state = "OFFLINE"


        # 통신이 끊긴 경우에는 현재 시각까지 계산하지 않고
        # 마지막 측정 시각까지만 계산
        if in_excursion:

            current_excursion_seconds = (
                last_measured_at
                - excursion_start
            ).total_seconds()


    elif in_excursion:

        current_state = "EXCURSION"


        # 현재도 통신 중이고 이탈 상태이므로
        # 현재 시각까지 이탈 지속시간 계산
        current_excursion_seconds = (
            current_time
            - excursion_start
        ).total_seconds()


    else:

        current_state = "NORMAL"


    # --------------------------------------------------
    # 6. 누적 이탈시간
    # --------------------------------------------------

    total_seconds = (
        completed_excursion_seconds
        + current_excursion_seconds
    )


    total_minutes = round(
        total_seconds / 60,
        1
    )


    current_excursion_minutes = round(
        current_excursion_seconds / 60,
        1
    )


    # --------------------------------------------------
    # 7. 결과 반환
    # --------------------------------------------------

    return {
        "event_count": event_count,

        "total_minutes": total_minutes,

        "current_state": current_state,

        "current_excursion_minutes":
            current_excursion_minutes,

        "allowed_min": allowed_min,

        "allowed_max": allowed_max
    }



# --------------------------------------------------
# DB Viewer 목록 조회
# 기존 단건 조회 API와 별도로 목록/검색/페이지 이동을 제공합니다.
# --------------------------------------------------

def _search_pattern(value: str) -> str:
    # %와 _도 검색어 자체로 취급합니다. 값은 SQL 매개변수로 전달합니다.
    value = value.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return "%" + value + "%"


def _viewer_page(select_sql, from_sql, conditions, parameters, order_sql, page, page_size):
    # SQL 구조는 아래 세 API에서 정한 문자열만 사용합니다.
    # 검색어와 필터 값은 반드시 별도 매개변수로 전달합니다.
    where_sql = " WHERE " + " AND ".join(conditions) if conditions else ""
    try:
        with closing(get_connection()) as connection:
            # 개수와 목록을 같은 DB 시점에서 읽고, 이 연결에서는 쓰기 작업을 하지 않습니다.
            connection.set_session(readonly=True, isolation_level="REPEATABLE READ")
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) " + from_sql + where_sql, tuple(parameters))
                total = cursor.fetchone()[0]
                cursor.execute(
                    select_sql + " " + from_sql + where_sql + " ORDER BY " + order_sql
                    + " LIMIT %s OFFSET %s",
                    tuple(parameters) + (page_size, (page - 1) * page_size),
                )
                columns = [column[0] for column in cursor.description]
                items = []
                for row in cursor.fetchall():
                    item = dict(zip(columns, row))
                    for name, value in item.items():
                        if isinstance(value, (datetime, date)):
                            item[name] = value.isoformat()
                        elif isinstance(value, float) and not math.isfinite(value):
                            item[name] = None
                    items.append(item)
    except DatabaseError as error:
        # 연결 정보나 SQL 내용을 응답에 노출하지 않습니다.
        logger.error("DB Viewer query failed (%s)", type(error).__name__)
        raise HTTPException(status_code=503, detail="DB 조회에 실패했습니다. DB 연결과 서버 로그를 확인해주세요.") from None

    total_pages = (total + page_size - 1) // page_size
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "has_next": page < total_pages,
    }


@app.get("/api/devices", summary="장치 목록 조회", tags=["DB Viewer"])
def list_devices(
    q: str = Query(default="", max_length=100, description="장치 ID 또는 시리얼 번호 검색"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
):
    conditions, parameters = [], []
    if q.strip():
        conditions.append("(d.device_id ILIKE %s OR d.serial_number ILIKE %s)")
        parameters.extend([_search_pattern(q)] * 2)

    return _viewer_page(
        """SELECT d.device_id, d.serial_number, d.firmware_version, d.battery,
                  d.status AS stored_status, d.registered_at,
                  (SELECT MAX(s.received_at) FROM sensor_data s
                   WHERE s.device_id = d.device_id) AS last_seen,
                  CASE WHEN d.status = 'DISCOVERED' THEN 'UNKNOWN'
                       WHEN (SELECT MAX(s.received_at) FROM sensor_data s
                             WHERE s.device_id = d.device_id)
                            BETWEEN LOCALTIMESTAMP - INTERVAL '1 minute' AND LOCALTIMESTAMP
                       THEN 'ONLINE' ELSE 'OFFLINE' END AS status""",
        "FROM device d", conditions, parameters, "d.device_id ASC", page, page_size,
    )


@app.get("/api/shipments", summary="배송 목록 조회", tags=["DB Viewer"])
def list_shipments(
    q: str = Query(default="", max_length=100, description="배송 ID, 운송장 번호 또는 제품명 검색"),
    status: str | None = Query(default=None, max_length=100, description="저장된 운송 상태와 정확히 일치"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
):
    conditions, parameters = [], []
    if q.strip():
        conditions.append("(s.shipment_id ILIKE %s OR s.tracking_number ILIKE %s OR s.product_name ILIKE %s)")
        parameters.extend([_search_pattern(q)] * 3)
    if status:
        conditions.append("s.status = %s")
        parameters.append(status)

    return _viewer_page(
        """SELECT s.shipment_id, s.tracking_number, s.product_name, s.min_temp,
                  s.max_temp, s.origin, s.destination, s.started_at, s.ended_at, s.status""",
        "FROM shipment s", conditions, parameters,
        "s.started_at DESC NULLS LAST, s.shipment_id ASC", page, page_size,
    )


def _sensor_filters(device_id, shipment_id, start_date, end_date, state, *,
                    unassigned=False, allow_tracking_number=False):
    if start_date and end_date and start_date > end_date:
        raise HTTPException(status_code=422, detail="시작일은 종료일보다 늦을 수 없습니다.")
    if end_date == date.max:
        raise HTTPException(status_code=422, detail="종료일은 9999-12-31보다 이전이어야 합니다.")

    conditions, parameters = [], []
    for column, value in (("device_id", device_id), ("state", state)):
        if value:
            conditions.append("s." + column + " = %s")
            parameters.append(value)
    if unassigned:
        conditions.append("s.shipment_id IS NULL")
    if shipment_id:
        if allow_tracking_number:
            conditions.append("(s.shipment_id = %s OR sh.tracking_number = %s)")
            parameters.extend([shipment_id, shipment_id])
        else:
            conditions.append("s.shipment_id = %s")
            parameters.append(shipment_id)
    if start_date:
        conditions.append("s.measured_at >= %s")
        parameters.append(datetime.combine(start_date, time.min))
    if end_date:
        conditions.append("s.measured_at < %s")
        parameters.append(datetime.combine(end_date + timedelta(days=1), time.min))

    return conditions, parameters


@app.get("/api/sensor-data", summary="측정 기록 조회", tags=["DB Viewer"])
def list_sensor_data(
    device_id: str | None = Query(default=None, max_length=100),
    shipment_id: str | None = Query(default=None, max_length=100),
    start_date: date | None = Query(default=None, description="측정 시작일 (포함), 예: 2026-10-11"),
    end_date: date | None = Query(default=None, description="측정 종료일 (포함), DB에 저장된 날짜 기준"),
    state: str | None = Query(default=None, max_length=100, description="저장된 센서 상태와 정확히 일치"),
    unassigned: bool = Query(default=False, description="배송과 연결되지 않은 측정값만 조회"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
):
    conditions, parameters = _sensor_filters(
        device_id, shipment_id, start_date, end_date, state, unassigned=unassigned,
    )

    return _viewer_page(
        """SELECT s.data_id, s.device_id, s.shipment_id, s.sequence_no,
                  s.measured_at, s.received_at, s.temperature, s.state""",
        "FROM sensor_data s", conditions, parameters,
        "s.measured_at DESC NULLS LAST, s.data_id DESC", page, page_size,
    )



@app.get("/api/sensor-data/groups", summary="배송·장치별 측정 기록 묶음 조회", tags=["DB Viewer"])
def list_sensor_groups(
    device_id: str | None = Query(default=None, max_length=100),
    shipment_id: str | None = Query(default=None, max_length=100),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    state: str | None = Query(default=None, max_length=100),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
):
    conditions, parameters = _sensor_filters(
        device_id, shipment_id, start_date, end_date, state, allow_tracking_number=True,
    )
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    grouped = """FROM (
        SELECT s.shipment_id, s.device_id, sh.tracking_number, sh.product_name,
               count(*) AS record_count, min(s.sequence_no) AS seq_from, max(s.sequence_no) AS seq_to,
               min(s.measured_at) AS measured_from, max(s.measured_at) AS measured_to,
               min(finite.temperature) AS min_temp, max(finite.temperature) AS max_temp
        FROM sensor_data s
        LEFT JOIN shipment sh ON sh.shipment_id = s.shipment_id
        LEFT JOIN LATERAL (
            SELECT s.temperature WHERE s.temperature > '-Infinity'::double precision
              AND s.temperature < 'Infinity'::double precision
        ) finite ON TRUE
    """ + where + """
        GROUP BY s.shipment_id, s.device_id, sh.tracking_number, sh.product_name
    ) AS grouped"""
    return _viewer_page(
        "SELECT *", grouped, [], parameters,
        "measured_to DESC NULLS LAST, shipment_id ASC NULLS LAST, device_id ASC", page, page_size,
    )


@app.get("/api/ingest-groups", summary="송장·로거별 수신 기록 묶음 조회", tags=["허브 수신"])
def list_ingest_groups(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=10, ge=1, le=100),
):
    # A matching shipment can span many MQTT batches. Unmatched or conflicting
    # batches keep their own identities so unrelated uploads do not merge.
    grouped = """FROM (
        SELECT b.shipment_id, b.hub_id, b.node_id, b.match_status,
               coalesce(sh.tracking_number, max(b.invoice_no)) AS invoice_no,
               sh.product_name, count(*) AS batch_count, sum(b.record_count)::bigint AS record_count,
               min(b.seq_from) AS seq_from, max(b.seq_to) AS seq_to,
               sum(b.receipt_count - 1)::bigint AS retry_count, max(b.last_received_at) AS last_received_at,
               CASE WHEN b.match_status = 'MATCHED' AND b.shipment_id IS NOT NULL THEN NULL
                    ELSE b.ingest_batch_id END AS original_batch
        FROM ingest_batch b LEFT JOIN shipment sh ON sh.shipment_id = b.shipment_id
        GROUP BY b.shipment_id, b.hub_id, b.node_id, b.match_status, sh.tracking_number,
                 sh.product_name, original_batch
    ) AS grouped"""
    return _viewer_page(
        "SELECT *", grouped, [], [],
        "last_received_at DESC, hub_id, node_id, shipment_id NULLS LAST, match_status, original_batch NULLS LAST",
        page, page_size,
    )


@app.get("/api/backup-status", summary="백업·복원 결과 조회", tags=["관리"])
def get_backup_status():
    try:
        return JSONResponse(content=read_backup_status(), headers={"Cache-Control": "no-store"})
    except OSError:
        raise HTTPException(status_code=503, detail="백업 기록을 읽을 수 없습니다. 파일 접근 상태를 확인해주세요.") from None


@app.get("/dashboard/certificate.css", include_in_schema=False)
def certificate_styles():
    return FileResponse(Path(__file__).resolve().parent / "certificate.css", media_type="text/css")


@app.get("/dashboard/certificate", response_class=HTMLResponse, summary="배송 출하증명서 초안", tags=["출하증명서"])
def shipment_certificate(shipment_id: str = Query(min_length=1, max_length=100)):
    try:
        report = load_certificate(get_connection, shipment_id)
    except DatabaseError as error:
        logger.error("Certificate query failed (%s)", type(error).__name__)
        raise HTTPException(status_code=503, detail="출하증명서를 불러오지 못했습니다. DB 연결을 확인하고 다시 시도해주세요.") from None
    if report is None:
        raise HTTPException(status_code=404, detail="해당 배송을 찾을 수 없습니다. 배송 ID를 확인해주세요.")
    return HTMLResponse(editor_page(report), headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@app.get("/api/operations", summary="서버 저장 현황", tags=["관리"])
def operations_summary():
    try:
        with closing(get_connection()) as connection:
            connection.set_session(readonly=True, isolation_level="REPEATABLE READ")
            with connection.cursor() as cursor:
                cursor.execute("""SELECT
                    (SELECT count(*) FROM device), (SELECT count(*) FROM shipment),
                    (SELECT count(*) FROM sensor_data), (SELECT max(received_at) FROM sensor_data),
                    (SELECT count(*) FROM shipment WHERE min_temp IS NULL OR max_temp IS NULL OR min_temp > max_temp),
                    (SELECT count(*) FROM sensor_data d JOIN shipment s USING(shipment_id)
                     WHERE d.measured_at < s.started_at OR d.measured_at > s.ended_at)""")
                devices, shipments, records, last_received, limits_missing, outside_period = cursor.fetchone()
        return {"devices": devices, "shipments": shipments, "records": records,
                "last_received": last_received.isoformat() if last_received else None,
                "limits_missing": limits_missing, "outside_period": outside_period}
    except DatabaseError as error:
        logger.error("Operations summary failed (%s)", type(error).__name__)
        raise HTTPException(503, "DB 저장 현황을 확인하지 못했습니다.") from None

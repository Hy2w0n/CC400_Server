"""Operator-confirmed physical arrival, separate from telemetry completeness."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import logging
from typing import Annotated
from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, StringConstraints, UUID4, ValidationError, field_validator
from psycopg2 import Error as DatabaseError
from psycopg2.extras import RealDictCursor
from starlette.concurrency import run_in_threadpool
from database import get_connection

router=APIRouter(tags=['담당자 입고 확인'])
logger=logging.getLogger(__name__)
KST=timezone(timedelta(hours=9))
Name=Annotated[str,StringConstraints(strict=True,strip_whitespace=True,min_length=1,max_length=100)]
Note=Annotated[str,StringConstraints(strict=True,strip_whitespace=True,max_length=500)]

class ArrivalConfirm(BaseModel):
    model_config=ConfigDict(extra='forbid')
    request_id:UUID4
    arrived_at:datetime
    confirmed_by:Name
    note:Note=''

    @field_validator('arrived_at')
    @classmethod
    def aware(cls,value):
        if value.tzinfo is None or value.utcoffset() is None:raise ValueError('Timezone required')
        return value.astimezone(timezone.utc)

    @field_validator('confirmed_by','note')
    @classmethod
    def plain_text(cls,value):
        if any(ord(c)<32 or ord(c)==127 for c in value):raise ValueError('Control characters')
        value.encode('utf-8')
        return value

def ready(cur):
    cur.execute("SELECT to_regclass('public.shipment_arrival') IS NOT NULL AS ready")
    return cur.fetchone()['ready']

def read_arrival(factory,shipment_id):
    with closing(factory()) as conn:
        conn.set_session(readonly=True,isolation_level='REPEATABLE READ')
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT shipment_id,status,started_at,ended_at FROM public.shipment WHERE shipment_id=%s',(shipment_id,))
            shipment=cur.fetchone()
            if not shipment:raise HTTPException(404,'송장을 찾을 수 없습니다.')
            enabled=ready(cur);arrival=None
            if enabled:
                cur.execute('SELECT request_id,shipment_id,arrived_at,confirmed_by,note,recorded_at FROM public.shipment_arrival WHERE shipment_id=%s',(shipment_id,))
                arrival=cur.fetchone()
            cur.execute("SELECT to_regclass('public.shipment_hub_arrival') IS NOT NULL AS ready")
            automatic=None
            if cur.fetchone()['ready']:
                cur.execute('SELECT * FROM public.shipment_hub_arrival WHERE shipment_id=%s',(shipment_id,))
                automatic=cur.fetchone()
            cur.execute('''SELECT count(*) AS records,count(*) FILTER (WHERE r.sensor_data_id IS NOT NULL) AS projected,
                count(*) FILTER (WHERE NOT r.time_synced) AS untimed,max(r.received_at) AS last_received_at,
                min(r.measured_at) AS first_measured_at,max(r.measured_at) AS last_measured_at
                FROM public.ingest_record r JOIN public.ingest_batch b USING(ingest_batch_id) WHERE b.shipment_id=%s''',(shipment_id,))
            collection=dict(cur.fetchone(),completeness='UNKNOWN')
            cur.execute('''SELECT n.hub_id,n.node_id,n.last_received_at,n.latest_retained,n.latest_payload->'matching' AS matching,
                n.latest_payload->'unsent' AS unsent
                FROM public.shipment_hub_command c JOIN public.hub_node_status n ON n.hub_id=c.hub_id AND n.node_id=c.node_id
                WHERE c.shipment_id=%s ORDER BY c.created_at DESC LIMIT 1''',(shipment_id,))
            hub=cur.fetchone()
    return dict(enabled=enabled,shipment=dict(shipment),arrival=dict(arrival) if arrival else None,
        collection=collection,hub=dict(hub) if hub else None,hub_arrival=dict(automatic) if automatic else None)

def confirm_arrival(factory,shipment_id,body):
    with closing(factory()) as conn,conn,conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SET LOCAL statement_timeout='15s'");cur.execute("SET LOCAL lock_timeout='5s'")
        cur.execute('SELECT pg_advisory_xact_lock(20261123,182400)')
        if not ready(cur):raise HTTPException(503,'입고 확인용 DB 준비 도구를 먼저 실행해주세요.')
        cur.execute('SELECT * FROM public.shipment_arrival WHERE shipment_id=%s OR request_id=%s',(shipment_id,str(body.request_id)))
        old=cur.fetchone()
        if old:
            if (old['shipment_id'],str(old['request_id']),old['arrived_at'],old['confirmed_by'],old['note'])!=(shipment_id,str(body.request_id),body.arrived_at,body.confirmed_by,body.note):
                raise HTTPException(409,'이미 입고 확인이 저장됐거나 같은 요청의 내용이 달라졌습니다. 기존 결과를 확인해주세요.')
            return dict(old),False
        cur.execute('SELECT status,started_at FROM public.shipment WHERE shipment_id=%s FOR UPDATE',(shipment_id,))
        shipment=cur.fetchone()
        if not shipment:raise HTTPException(404,'송장을 찾을 수 없습니다.')
        if shipment['status'] not in ('IN_TRANSIT','ARRIVED'):raise HTTPException(409,'운송 중 또는 허브 입고 확인 상태의 송장만 담당자 확인을 저장할 수 있습니다.')
        now=datetime.now(timezone.utc);local=body.arrived_at.astimezone(KST).replace(tzinfo=None)
        if body.arrived_at>now+timedelta(minutes=5):raise HTTPException(422,'입고 시각을 미래로 입력할 수 없습니다.')
        if shipment['started_at'] is not None and local<shipment['started_at']:
            raise HTTPException(422,'입고 시각은 출발 시각 이후여야 합니다.')
        cur.execute('''INSERT INTO public.shipment_arrival(request_id,shipment_id,arrived_at,confirmed_by,note)
            VALUES (%s,%s,%s,%s,%s) RETURNING *''',(str(body.request_id),shipment_id,body.arrived_at,body.confirmed_by,body.note))
        arrival=dict(cur.fetchone())
        cur.execute("UPDATE public.shipment SET status='DELIVERED',ended_at=%s WHERE shipment_id=%s",(local,shipment_id))
    return arrival,True

@router.get('/api/shipments/{shipment_id}/arrival',summary='입고 확인 및 배송 수집 상태')
def arrival_state(shipment_id:str):
    try:data=read_arrival(get_connection,shipment_id)
    except DatabaseError as error:
        logger.error('Arrival read failed (%s)',type(error).__name__)
        raise HTTPException(503,'입고·수집 상태를 조회하지 못했습니다.') from None
    return JSONResponse(jsonable_encoder(data),headers={'Cache-Control':'no-store'})

@router.post('/api/shipments/{shipment_id}/arrival',summary='담당자가 실제 입고 확인')
async def arrival_confirm(shipment_id:str,request:Request):
    if request.headers.get('origin','').rstrip('/')!=str(request.base_url).rstrip('/'):
        raise HTTPException(403,'FastAPI Dashboard에서 입고 확인해주세요.')
    raw=bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw)>8192:raise HTTPException(413,'입력 내용이 너무 큽니다.')
    try:body=ArrivalConfirm.model_validate_json(bytes(raw))
    except ValidationError:raise HTTPException(422,'입고 시각과 확인자 이름을 올바르게 입력해주세요.') from None
    try:arrival,created=await run_in_threadpool(confirm_arrival,get_connection,shipment_id,body)
    except DatabaseError as error:
        logger.error('Arrival write failed (%s)',type(error).__name__)
        raise HTTPException(503,'저장 결과를 확인하지 못했습니다. 같은 요청으로 다시 확인해주세요.') from None
    return JSONResponse(jsonable_encoder(dict(arrival=arrival,created=created)),status_code=201 if created else 200,headers={'Cache-Control':'no-store'})

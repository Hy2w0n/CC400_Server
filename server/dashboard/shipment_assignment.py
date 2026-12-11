"""Queue a durable logger assignment. Only EC2 ingest sends MQTT commands."""
from contextlib import closing
import logging,math
from fastapi import APIRouter,HTTPException,Query,Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel,ConfigDict,Field,StringConstraints,UUID4,ValidationError,field_validator
from typing import Annotated
from psycopg2 import Error as DatabaseError
from psycopg2.extras import Json,RealDictCursor
from starlette.concurrency import run_in_threadpool
from database import get_connection
from measurement_config import requested_config
from shipment_logger_release import release_enabled, router as release_router

router=APIRouter(tags=['송장 로거 배정'])
router.include_router(release_router)
logger=logging.getLogger(__name__)
ACTIVE="closed_at IS NULL AND state IN ('PENDING','APPLIED','CONFLICT')"
PUBLIC='cmd_id,shipment_id,invoice_no,hub_id,node_id,device_id,state,created_at,next_attempt_at,attempt_count,last_attempt_at,last_broker_ack_at,last_error_type,first_result,latest_result,result_received_at,result_count,start_received_at,attention_reason,closed_at,payload'


class AssignLogger(BaseModel):
    model_config=ConfigDict(extra='forbid')
    request_id:UUID4
    hub_id:Annotated[str,StringConstraints(strict=True,min_length=1,max_length=50)]
    node_id:int=Field(strict=True,ge=0,le=4294967295)

    @field_validator('hub_id')
    @classmethod
    def valid_hub(cls,value):
        if any(ord(c)<32 or c in '/+#' for c in value):raise ValueError('Invalid hub ID')
        try:value.encode('utf-8')
        except UnicodeError:raise ValueError('Invalid hub ID') from None
        return value


def check_id(value):
    if not value or len(value)>50 or any(ord(c)<32 for c in value):raise HTTPException(422,'배송 ID를 확인해주세요.')


def queued_assignment(factory,shipment_id,body):
    check_id(shipment_id);identifier=str(body.request_id)
    with closing(factory()) as conn,conn,conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SET LOCAL statement_timeout='15s'");cur.execute("SET LOCAL lock_timeout='5s'")
        cur.execute('SELECT pg_advisory_xact_lock(20261123,182400)')
        cur.execute('SELECT '+PUBLIC+' FROM shipment_hub_command WHERE cmd_id=%s',(identifier,));existing=cur.fetchone()
        if existing:
            if (existing['shipment_id'],existing['hub_id'],existing['node_id'])!=(shipment_id,body.hub_id,body.node_id):
                raise HTTPException(409,'같은 전송 요청의 송장이나 로거가 변경됐습니다. 저장된 전송 결과를 확인해주세요.')
            return dict(existing),False
        cur.execute('SELECT shipment_id,tracking_number,status,min_temp,max_temp,interval_s FROM shipment WHERE shipment_id=%s',(shipment_id,));shipment=cur.fetchone()
        if not shipment:raise HTTPException(404,'송장을 찾을 수 없습니다.')
        if shipment['status']!='CREATED':raise HTTPException(409,'생성 완료 상태의 송장에 로거를 지정할 수 있습니다.')
        invoice=shipment['tracking_number'] or shipment_id
        if not isinstance(invoice,str) or not invoice or len(invoice)>100 or any(ord(c)<32 for c in invoice):
            raise HTTPException(409,'송장 번호를 확인해주세요.')
        cur.execute('SELECT count(*) AS n FROM shipment WHERE shipment_id=%s OR tracking_number=%s',(invoice,invoice))
        if cur.fetchone()['n']!=1:raise HTTPException(409,'같은 송장 번호가 여러 배송에 연결돼 있습니다. 먼저 송장 번호를 확인해주세요.')
        cur.execute('SELECT device_id FROM hub_node_status WHERE hub_id=%s AND node_id=%s',(body.hub_id,body.node_id));node=cur.fetchone()
        if not node:raise HTTPException(409,'허브 status로 등록된 로거를 먼저 선택해주세요.')
        cur.execute('SELECT cmd_id FROM shipment_hub_command WHERE '+ACTIVE+' AND (shipment_id=%s OR (hub_id=%s AND node_id=%s)) LIMIT 1',
                    (shipment_id,body.hub_id,body.node_id))
        if cur.fetchone():raise HTTPException(409,'송장이나 로거에 진행 중인 배정이 있습니다. 전송 결과를 새로 확인해주세요.')
        try:config=requested_config(shipment)
        except ValueError:raise HTTPException(409,'송장의 허용 온도와 측정 주기를 확인해주세요.') from None
        payload=dict(cmd_id=identifier,cmd='assign_shipment',invoice_no=invoice,node_id=body.node_id,config=config)
        cur.execute('''INSERT INTO shipment_hub_command(cmd_id,shipment_id,invoice_no,hub_id,node_id,device_id,payload)
            VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING '''+PUBLIC,
            (identifier,shipment_id,invoice,body.hub_id,body.node_id,node['device_id'],Json(payload)))
        row=dict(cur.fetchone())
    return row,True


def assignment_state(factory,shipment_id):
    check_id(shipment_id)
    with closing(factory()) as conn:
        conn.set_session(readonly=True,isolation_level='REPEATABLE READ')
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT shipment_id,tracking_number,status,started_at,min_temp,max_temp,interval_s FROM shipment WHERE shipment_id=%s',(shipment_id,));shipment=cur.fetchone()
            if not shipment:raise HTTPException(404,'송장을 찾을 수 없습니다.')
            cur.execute('SELECT '+PUBLIC+' FROM shipment_hub_command WHERE shipment_id=%s ORDER BY CASE WHEN '+ACTIVE+
                        ' THEN 0 ELSE 1 END,created_at DESC,cmd_id DESC LIMIT 1',(shipment_id,));command=cur.fetchone()
            cur.execute('SELECT '+PUBLIC+' FROM shipment_hub_command WHERE shipment_id=%s ORDER BY created_at DESC,cmd_id DESC LIMIT 20',(shipment_id,))
            history=[dict(row) for row in cur.fetchall()]
            start=None
            if command:
                cur.execute('SELECT payload,conflict FROM shipment_start_event WHERE cmd_id=%s ORDER BY first_received_at DESC LIMIT 1',
                    (command['cmd_id'],))
                start=cur.fetchone()
    return dict(shipment=dict(shipment),command=dict(command) if command else None,history=history,release_enabled=release_enabled(),start_event=dict(start) if start else None,retry_interval_seconds=120)


def logger_options(factory,q='',page=1,page_size=20):
    pattern='%'+q.strip().replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
    clause='WHERE n.hub_id ILIKE %s OR n.node_id::text ILIKE %s OR n.device_id ILIKE %s' if q.strip() else ''
    params=[pattern]*3 if q.strip() else []
    with closing(factory()) as conn:
        conn.set_session(readonly=True,isolation_level='REPEATABLE READ')
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('SELECT count(*) AS n FROM hub_node_status n '+clause,params);total=cur.fetchone()['n']
            cur.execute('''SELECT n.hub_id,n.node_id,n.device_id,n.last_received_at,n.latest_retained,n.latest_payload->'matching' AS reported_matching,
                c.invoice_no AS active_invoice_no,c.state AS assignment_state
                FROM hub_node_status n LEFT JOIN shipment_hub_command c ON c.hub_id=n.hub_id AND c.node_id=n.node_id AND
                c.closed_at IS NULL AND c.state IN ('PENDING','APPLIED','CONFLICT') '''+clause+
                ' ORDER BY n.last_received_at DESC,n.hub_id,n.node_id LIMIT %s OFFSET %s',params+[page_size,(page-1)*page_size])
            items=[dict(row,available=row['active_invoice_no'] is None) for row in cur.fetchall()]
    return dict(items=items,total=total,page=page,page_size=page_size,total_pages=math.ceil(total/page_size),has_next=page*page_size<total)


@router.get('/api/logger-assignment-options',summary='송장에 지정할 등록 로거 조회')
def options(q:str=Query('',max_length=100),page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100)):
    try:data=logger_options(get_connection,q,page,page_size)
    except DatabaseError as error:
        logger.error('Logger options failed (%s)',type(error).__name__)
        raise HTTPException(503,'배정할 로거 목록을 불러오지 못했습니다.') from None
    return JSONResponse(jsonable_encoder(data),headers={'Cache-Control':'no-store'})


@router.get('/api/shipments/{shipment_id}/logger-assignment',summary='송장 로거 배정 및 허브 응답 조회')
def state(shipment_id:str):
    try:data=assignment_state(get_connection,shipment_id)
    except DatabaseError as error:
        logger.error('Assignment state failed (%s)',type(error).__name__)
        raise HTTPException(503,'로거 배정 상태를 불러오지 못했습니다.') from None
    return JSONResponse(jsonable_encoder(data),headers={'Cache-Control':'no-store'})


@router.post('/api/shipments/{shipment_id}/logger-assignment',summary='로거 지정 및 허브 전송 요청',status_code=201,
             openapi_extra={'requestBody':{'required':True,'content':{'application/json':{'schema':AssignLogger.model_json_schema()}}}})
async def assign(shipment_id:str,request:Request):
    if request.headers.get('origin','').rstrip('/')!=str(request.base_url).rstrip('/'):
        raise HTTPException(403,'FastAPI Dashboard에서 로거를 지정해주세요.')
    raw=bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw)>4096:raise HTTPException(413,'요청 내용이 너무 큽니다.')
    try:body=AssignLogger.model_validate_json(bytes(raw))
    except ValidationError:raise HTTPException(422,'등록된 허브와 로거를 올바르게 선택해주세요.') from None
    try:command,created=await run_in_threadpool(queued_assignment,get_connection,shipment_id,body)
    except DatabaseError as error:
        logger.error('Assignment queue failed (%s)',type(error).__name__)
        raise HTTPException(503,'전송 요청 저장 결과를 확인하지 못했습니다. 같은 요청으로 다시 확인해주세요.') from None
    return JSONResponse(jsonable_encoder(dict(command=command,created=created)),status_code=201 if created else 200,headers={'Cache-Control':'no-store'})

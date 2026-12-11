"""Create an unstarted shipment. No logger assignment or MQTT side effects."""
from contextlib import closing
import logging
import secrets
from typing import Annotated
from fastapi import APIRouter, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, UUID4, ValidationError, field_validator, model_validator
from psycopg2 import Error as DatabaseError
from psycopg2.extras import RealDictCursor
from database import get_connection
from measurement_config import MeasurementConfig
from starlette.concurrency import run_in_threadpool

router=APIRouter(tags=['송장 생성'])
logger=logging.getLogger(__name__)
Text=Annotated[str,StringConstraints(strict=True,strip_whitespace=True,min_length=1,max_length=100)]
COLUMNS='shipment_id,tracking_number,product_name,min_temp,max_temp,origin,destination,started_at,ended_at,status,interval_s'


class ShipmentCreate(BaseModel):
    model_config=ConfigDict(extra='forbid')
    request_id: UUID4
    product_name: Text
    origin: Text
    destination: Text
    min_temp: float=Field(strict=True,allow_inf_nan=False)
    max_temp: float=Field(strict=True,allow_inf_nan=False)

    interval_s:int=Field(default=600,strict=True,ge=1,le=65535)

    @field_validator('product_name','origin','destination')
    @classmethod
    def plain_text(cls,value):
        if any(ord(c)<32 or ord(c)==127 for c in value):
            raise ValueError('제어 문자는 입력할 수 없습니다.')
        try:value.encode('utf-8')
        except UnicodeError:raise ValueError('올바른 문자로 입력해주세요.') from None
        return value

    @model_validator(mode='after')
    def temperature_range(self):
        MeasurementConfig(interval_s=self.interval_s,temp_high_c=self.max_temp,temp_low_c=self.min_temp)
        return self


def shipment_identifier(request_id):
    return 'CC-'+request_id.hex.upper()


def allocate_invoice(cur):
    for _ in range(16):
        candidate=str(100_000_000_000+secrets.randbelow(900_000_000_000))
        cur.execute('SELECT 1 FROM public.shipment WHERE shipment_id=%s OR tracking_number=%s LIMIT 1',
                    (candidate,candidate))
        if cur.fetchone() is None:
            return candidate
    raise HTTPException(503,'송장 번호 발급을 다시 시도해주세요.')


def create_shipment(factory,body):
    identifier=shipment_identifier(body.request_id)
    values=(body.product_name,body.min_temp,body.max_temp,body.origin,body.destination)
    with closing(factory()) as conn,conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SET LOCAL statement_timeout='15s'")
            cur.execute("SET LOCAL lock_timeout='5s'")
            # Serializes alias checking and insertion across this API's concurrent requests.
            cur.execute('SELECT pg_advisory_xact_lock(20261123,182300)')
            cur.execute('SELECT '+COLUMNS+' FROM public.shipment WHERE shipment_id=%s',(identifier,))
            existing=cur.fetchone()
            if existing:
                previous=tuple(existing[k] for k in ('product_name','min_temp','max_temp','origin','destination'))
                if previous!=values or (existing['interval_s']!=body.interval_s and (existing['interval_s'] is not None or 'interval_s' in body.model_fields_set)):
                    raise HTTPException(409,'같은 저장 요청으로 다른 내용이 전달됐습니다. 기존 송장을 조회해주세요.')
                # Preserve later transport status/timestamps; a retry never resets the shipment.
                return dict(existing),False
            invoice=allocate_invoice(cur)
            cur.execute('''INSERT INTO public.shipment
                (shipment_id,tracking_number,product_name,min_temp,max_temp,origin,destination,status,interval_s)
                VALUES (%s,%s,%s,%s,%s,%s,%s,'CREATED',%s) RETURNING '''+COLUMNS,
                (identifier,invoice,*values,body.interval_s))
            result=dict(cur.fetchone())
    return result,True


@router.post('/api/shipments',summary='송장 생성',status_code=201,openapi_extra={
    'requestBody':{'required':True,'content':{'application/json':{'schema':ShipmentCreate.model_json_schema()}}}})
async def shipment_create(request:Request):
    if request.headers.get('origin','').rstrip('/')!=str(request.base_url).rstrip('/'):
        raise HTTPException(403,'FastAPI Dashboard에서 송장을 생성해주세요.')
    raw=bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw)>8192:raise HTTPException(413,'송장 입력 내용이 너무 큽니다.')
    try:body=ShipmentCreate.model_validate_json(bytes(raw))
    except ValidationError:
        raise HTTPException(422,'제품명·출발지·도착지와 올바른 허용 온도를 입력해주세요. 지정되지 않은 항목은 저장할 수 없습니다.') from None
    try:
        result,created=await run_in_threadpool(create_shipment,get_connection,body)
    except DatabaseError as error:
        logger.error('Shipment create failed (%s)',type(error).__name__)
        raise HTTPException(503,'송장 저장 결과를 확인하지 못했습니다. 같은 내용으로 저장 결과 확인을 눌러주세요.') from None
    return JSONResponse(jsonable_encoder(dict(shipment=result,invoice_no=result['tracking_number'],created=created)),
                        status_code=201 if created else 200,headers={'Cache-Control':'no-store'})

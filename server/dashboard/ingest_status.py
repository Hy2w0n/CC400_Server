"""Read-only visibility for durable telemetry, including unmatched/untimed samples."""
from contextlib import closing
from datetime import datetime,timezone
import logging
from fastapi import APIRouter,HTTPException,Query
from psycopg2 import Error as DatabaseError
from psycopg2.extras import RealDictCursor
from database import get_connection

router=APIRouter(tags=['허브 수신'])
logger=logging.getLogger(__name__)

def read_ingest_status(connection_factory=get_connection,page=1,page_size=20,batch_page=1,batch_page_size=10):
    with closing(connection_factory()) as conn:
        conn.set_session(readonly=True,isolation_level='REPEATABLE READ')
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute('''SELECT
                (SELECT count(*) FROM public.ingest_batch) AS batches,
                (SELECT COALESCE(sum(receipt_count-1),0) FROM public.ingest_batch) AS batch_retries,
                (SELECT COALESCE(sum((receipt_count-1)*record_count),0) FROM public.ingest_batch) AS duplicate_records,
                (SELECT max(last_received_at) FROM public.ingest_batch WHERE receipt_count>1) AS last_duplicate_received,
                count(*) AS records,
                count(DISTINCT r.sensor_data_id) AS projected,
                count(*) FILTER (WHERE b.shipment_id IS NULL) AS unmatched,
                count(*) FILTER (WHERE NOT r.time_synced) AS untimed,
                count(*) FILTER (WHERE r.projection_status='PROJECTION_CONFLICT' OR b.match_status='INVOICE_CONFLICT') AS conflicts,
                (SELECT max(last_received_at) FROM public.ingest_batch) AS last_received
                FROM public.ingest_record r JOIN public.ingest_batch b USING(ingest_batch_id)''')
            summary=dict(cur.fetchone())
            summary={key:(value.isoformat() if isinstance(value,datetime) else int(value) if value is not None else None) for key,value in summary.items()}
            cur.execute('''SELECT r.ingest_record_id,b.hub_id,b.batch_id,r.device_id,r.sequence_no,
                b.invoice_no,b.shipment_id,b.match_status,r.temperature,r.flags,r.battery_raw,
                r.time_synced,r.measured_at,r.received_at,r.projection_status,r.sensor_data_id
                FROM public.ingest_record r JOIN public.ingest_batch b USING(ingest_batch_id)
                ORDER BY r.received_at DESC,r.ingest_record_id DESC LIMIT %s OFFSET %s''',
                (page_size,(page-1)*page_size))
            items=[]
            for row in cur.fetchall():
                item=dict(row)
                item['flags_hex']=f"0x{item['flags']:02X}"
                for key,value in item.items():
                    if isinstance(value,datetime):item[key]=value.isoformat()
                items.append(item)
            cur.execute('''SELECT hub_id,node_id,batch_id,seq_from,seq_to,record_count,receipt_count,
                first_received_at,last_received_at FROM public.ingest_batch
                ORDER BY last_received_at DESC,ingest_batch_id DESC LIMIT %s OFFSET %s''',
                (batch_page_size,(batch_page-1)*batch_page_size))
            batches=[]
            for row in cur.fetchall():
                item=dict(row)
                item['retry_count']=item['receipt_count']-1
                item['duplicate_records']=item['retry_count']*item['record_count']
                for key,value in item.items():
                    if isinstance(value,datetime):item[key]=value.isoformat()
                batches.append(item)
    return dict(summary=summary,items=items,page=page,page_size=page_size,
                has_next=page*page_size<summary['records'],batches=batches,
                batch_page=batch_page,batch_page_size=batch_page_size,
                batch_has_next=batch_page*batch_page_size<summary['batches'],
                checked_at=datetime.now(timezone.utc).isoformat())

@router.get('/api/ingest-status',summary='허브 원본 수신과 보류 기록 조회')
def ingest_status(page:int=Query(1,ge=1),page_size:int=Query(20,ge=1,le=100),
                  batch_page:int=Query(1,ge=1),batch_page_size:int=Query(10,ge=1,le=100)):
    try:
        return read_ingest_status(page=page,page_size=page_size,batch_page=batch_page,batch_page_size=batch_page_size)
    except DatabaseError as error:
        logger.error('Ingest status query failed (%s)',type(error).__name__)
        raise HTTPException(503,'허브 수신 기록을 조회하지 못했습니다. DB 연결과 수신 테이블 적용 상태를 확인해주세요.') from None

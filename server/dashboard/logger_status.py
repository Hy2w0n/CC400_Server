"""Read-only logger registry API. A status receipt is never an online assertion."""
from contextlib import closing
from datetime import datetime,timezone
import logging,math
from fastapi import APIRouter,HTTPException,Query
from psycopg2 import Error as DatabaseError
from psycopg2.extras import RealDictCursor
from database import get_connection

router=APIRouter(tags=['로거 등록'])
logger=logging.getLogger(__name__)


def read_loggers(factory,q='',page=1,page_size=50):
    pattern='%'+q.strip().replace('\\','\\\\').replace('%','\\%').replace('_','\\_')+'%'
    condition='WHERE hub_id ILIKE %s OR node_id::text ILIKE %s OR device_id ILIKE %s' if q.strip() else ''
    args=[pattern]*3 if q.strip() else []
    with closing(factory()) as conn:
        conn.set_session(readonly=True,isolation_level='REPEATABLE READ')
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT to_regclass('public.hub_node_status') AS registry")
            if cur.fetchone()['registry'] is None:
                raise HTTPException(503,'로거 status 저장 테이블이 아직 적용되지 않았습니다.')
            cur.execute('SELECT count(*) AS total FROM public.hub_node_status '+condition,args)
            total=cur.fetchone()['total']
            cur.execute('''SELECT hub_id,node_id,device_id,first_received_at,last_received_at,
                last_unretained_at,latest_payload,latest_retained,receipt_count FROM public.hub_node_status '''+
                condition+' ORDER BY last_received_at DESC,hub_id,node_id LIMIT %s OFFSET %s',args+[page_size,(page-1)*page_size])
            items=[]
            for row in cur.fetchall():
                item=dict(row,communication_status='UNKNOWN')
                for key,value in item.items():
                    if isinstance(value,datetime):item[key]=value.isoformat()
                items.append(item)
    return dict(items=items,total=total,page=page,page_size=page_size,total_pages=math.ceil(total/page_size),
        has_next=page*page_size<total,checked_at=datetime.now(timezone.utc).isoformat())


@router.get('/api/logger-nodes',summary='허브 status로 자동 등록된 로거 목록')
def logger_nodes(q:str=Query('',max_length=100),page:int=Query(1,ge=1),page_size:int=Query(50,ge=1,le=200)):
    try:
        return read_loggers(get_connection,q,page,page_size)
    except DatabaseError as error:
        logger.error('Logger registry query failed (%s)',type(error).__name__)
        raise HTTPException(503,'로거 목록을 불러오지 못했습니다. DB 연결과 status 테이블 적용 상태를 확인해주세요.') from None

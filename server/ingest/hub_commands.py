"""Durable command dispatch and correlated result/start handling. No inferred delivery."""
from contextlib import closing
from datetime import datetime,timedelta,timezone
from hashlib import sha256
from uuid import UUID,uuid4
import json,threading
from decimal import Decimal
from psycopg2.extras import Json,RealDictCursor

RESULT_TOPIC='hub/+/cmd_result'
START_TOPIC='hub/+/shipment/+'
LOCK=(20261123,182400)
ACTIVE="closed_at IS NULL AND state IN ('PENDING','APPLIED','CONFLICT')"
KST=timezone(timedelta(hours=9))


def safe_json(msg):
    def walk(value,depth=0):
        if depth>20:raise ValueError('Message is too deep')
        if isinstance(value,str):
            if '\x00' in value:raise ValueError('NUL is not supported')
            value.encode('utf-8')
        elif isinstance(value,dict):
            for key,item in value.items():walk(key,depth+1);walk(item,depth+1)
        elif isinstance(value,list):
            for item in value:walk(item,depth+1)
    if not isinstance(msg,dict):raise ValueError('Expected JSON object')
    walk(msg)
    text=json.dumps(msg,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(',',':'))
    if len(text.encode('utf-8'))>65536:raise ValueError('Message too large')
    return Json(msg,dumps=lambda value:json.dumps(value,ensure_ascii=False,allow_nan=False))


def cursor_settings(cur):
    cur.execute("SET LOCAL statement_timeout='15s'")
    cur.execute("SET LOCAL lock_timeout='5s'")
    cur.execute('SELECT pg_advisory_xact_lock(%s,%s)',LOCK)


def conflict(cur,row,reason,now):
    # A delayed contradictory result must also pause any replacement that now holds
    # the shipment/logger. Keep unique active reservations and all historical rows.
    cur.execute('SELECT cmd_id FROM shipment_hub_command WHERE cmd_id<>%s AND '+ACTIVE+
        ' AND ((hub_id=%s AND node_id=%s) OR shipment_id=%s) FOR UPDATE',
        (row['cmd_id'],row['hub_id'],row['node_id'],row['shipment_id']))
    others=cur.fetchall()
    for other in others:
        cur.execute("UPDATE shipment_hub_command SET state='CONFLICT',attention_reason='RELATED_ASSIGNMENT_CONFLICT',lease_token=NULL,lease_until=NULL WHERE cmd_id=%s",(other['cmd_id'],))
    cur.execute("UPDATE shipment_hub_command SET state='CONFLICT',attention_reason=%s,closed_at=%s,lease_token=NULL,lease_until=NULL WHERE cmd_id=%s",
                (reason,now if others or row['closed_at'] is not None else None,row['cmd_id']))


def handle_result(topic,msg,factory):
    raw=safe_json(msg);parts=topic.split('/')
    if len(parts)!=3 or parts[0]!='hub' or parts[2]!='cmd_result':raise ValueError('Invalid result topic')
    if not {'cmd_id','state','reason','at'}<=msg.keys() or msg['state'] not in ('applied','failed'):
        raise ValueError('Invalid command result')
    if not isinstance(msg['cmd_id'],str):raise ValueError('Invalid command ID')
    identifier=str(UUID(msg['cmd_id']));now=datetime.now(timezone.utc)
    with closing(factory()) as conn,conn,conn.cursor(cursor_factory=RealDictCursor) as cur:
        cursor_settings(cur)
        cur.execute('SELECT * FROM shipment_hub_command WHERE cmd_id=%s FOR UPDATE',(identifier,));row=cur.fetchone()
        if not row or row['hub_id']!=parts[1]:raise ValueError('Unknown command or wrong hub')
        cur.execute('''UPDATE shipment_hub_command SET first_result=COALESCE(first_result,%s),latest_result=%s,
            result_received_at=COALESCE(result_received_at,%s),result_count=result_count+1 WHERE cmd_id=%s''',(raw,raw,now,identifier))
        desired='APPLIED' if msg['state']=='applied' else 'FAILED'
        previous=row['first_result']['state'] if row['first_result'] else ('applied' if row['start_received_at'] else None)
        if row['state']=='CONFLICT' or (previous and previous!=msg['state']):
            conflict(cur,row,'CONFLICTING_RESULT',now);state='CONFLICT'
        else:
            cur.execute('UPDATE shipment_hub_command SET state=%s,lease_token=NULL,lease_until=NULL WHERE cmd_id=%s',(desired,identifier));state=desired
            if desired=='APPLIED':
                cur.execute("UPDATE shipment SET status='SENT' WHERE shipment_id=%s AND status='CREATED'",(row['shipment_id'],))
    return dict(cmd_id=identifier,state=state)


def handle_start(topic,msg,factory):
    raw=safe_json(msg)
    required={'schema','hub_id','invoice_no','node_id','start_seq','start_epoch','interval_s','started_at'}
    if not required<=msg.keys() or type(msg['schema']) is not int or msg['schema']!=1:raise ValueError('Invalid start schema')
    for name in ('node_id','start_seq'):
        if type(msg[name]) is not int or not 0<=msg[name]<=0xffffffff:raise ValueError('Invalid start sequence')
    invoice=msg['invoice_no']
    if not isinstance(invoice,str) or not invoice or len(invoice)>100 or any(ord(c)<32 for c in invoice):raise ValueError('Invalid start invoice')
    if not isinstance(msg['hub_id'],str) or topic!=f"hub/{msg['hub_id']}/shipment/{msg['node_id']}":raise ValueError('Start topic mismatch')
    epoch=msg['start_epoch'];interval=msg['interval_s']
    if epoch is not None and (type(epoch) is not int or not -(2**63)<=epoch<2**63):raise ValueError('Invalid start epoch')
    if interval is not None and (type(interval) is not int or not 0<interval<=0x7fffffff):raise ValueError('Invalid interval')
    stamp=datetime.fromtimestamp(epoch,KST).replace(tzinfo=None) if epoch is not None else None
    for key in ('temp_low_c','temp_high_c'):
        if key in msg:
            value=msg[key]
            if type(value) not in (int,float) or not -55<=value<=125 or Decimal(str(value)).normalize().as_tuple().exponent < -2:
                raise ValueError('Invalid applied temperature setting')
    if 'temp_low_c' in msg and 'temp_high_c' in msg and msg['temp_low_c']>=msg['temp_high_c']:
        raise ValueError('Invalid applied temperature range')
    core={k:msg[k] for k in ('hub_id','invoice_no','node_id','start_seq','start_epoch','interval_s')}
    core.update({key:float(msg[key]) for key in ('temp_low_c','temp_high_c') if key in msg})
    digest=sha256(json.dumps(core,sort_keys=True,separators=(',',':')).encode()).hexdigest();now=datetime.now(timezone.utc)
    with closing(factory()) as conn,conn,conn.cursor(cursor_factory=RealDictCursor) as cur:
        cursor_settings(cur)
        cur.execute('''SELECT * FROM shipment_hub_command WHERE invoice_no=%s AND hub_id=%s AND node_id=%s
            ORDER BY CASE WHEN closed_at IS NULL AND state IN ('PENDING','APPLIED','CONFLICT') THEN 0 ELSE 1 END,
            created_at DESC,cmd_id DESC LIMIT 1 FOR UPDATE''',(invoice,msg['hub_id'],msg['node_id']))
        row=cur.fetchone()
        if not row:raise ValueError('Unassigned shipment start')
        cur.execute('SELECT * FROM shipment_start_event WHERE invoice_no=%s AND node_id=%s AND start_seq=%s FOR UPDATE',
                    (invoice,msg['node_id'],msg['start_seq']));existing=cur.fetchone()
        if existing:
            changed=existing['core_sha256'].strip()!=digest
            cur.execute('UPDATE shipment_start_event SET last_received_at=%s,latest_payload=%s,receipt_count=receipt_count+1,conflict=conflict OR %s WHERE event_id=%s',
                        (now,raw,changed,existing['event_id']))
            if changed:conflict(cur,row,'START_PAYLOAD_CONFLICT',now)
            return dict(cmd_id=str(row['cmd_id']),duplicate=True,conflict=changed or existing['conflict'])
        requested=row['payload'].get('config')
        mismatch=bool(requested) and any(msg.get(key)!=requested[key] for key in ('interval_s','temp_low_c','temp_high_c') if key in msg)
        bad=mismatch or row['state'] in ('FAILED','CONFLICT') or row['start_received_at'] is not None
        cur.execute('SELECT status,started_at FROM shipment WHERE shipment_id=%s FOR UPDATE',(row['shipment_id'],));shipment=cur.fetchone()
        if stamp is not None and shipment['started_at'] is not None and shipment['started_at']!=stamp:bad=True
        cur.execute('''INSERT INTO shipment_start_event(event_id,cmd_id,hub_id,invoice_no,node_id,start_seq,start_epoch,
            interval_s,core_sha256,payload,latest_payload,first_received_at,last_received_at,conflict)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
            (str(uuid4()),row['cmd_id'],msg['hub_id'],invoice,msg['node_id'],msg['start_seq'],epoch,interval,digest,raw,raw,now,now,bad))
        if bad:conflict(cur,row,'APPLIED_CONFIG_MISMATCH' if mismatch else 'START_CONFLICT',now)
        else:
            cur.execute("UPDATE shipment_hub_command SET state='APPLIED',start_received_at=%s,lease_token=NULL,lease_until=NULL WHERE cmd_id=%s",(now,row['cmd_id']))
            cur.execute('''UPDATE shipment SET status=CASE WHEN status IN ('CREATED','SENT') THEN 'IN_TRANSIT' ELSE status END,
                started_at=COALESCE(started_at,%s) WHERE shipment_id=%s AND status NOT IN ('DELIVERED','COMPLETED','CANCELLED')''',(stamp,row['shipment_id']))
    return dict(cmd_id=str(row['cmd_id']),duplicate=False,conflict=bad)


def claim(factory,retry_seconds=120):
    now=datetime.now(timezone.utc);token=str(uuid4())
    with closing(factory()) as conn,conn,conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SET LOCAL statement_timeout='10s'")
        cur.execute('''SELECT * FROM shipment_hub_command WHERE state='PENDING' AND closed_at IS NULL
            AND next_attempt_at<=%s AND (lease_until IS NULL OR lease_until<=%s)
            ORDER BY created_at,cmd_id LIMIT 1 FOR UPDATE SKIP LOCKED''',(now,now));row=cur.fetchone()
        if not row:return None
        cur.execute('''UPDATE shipment_hub_command SET attempt_count=attempt_count+1,last_attempt_at=%s,next_attempt_at=%s,
            lease_token=%s,lease_until=%s WHERE cmd_id=%s''',
            (now,now+timedelta(seconds=retry_seconds),token,now+timedelta(seconds=30),row['cmd_id']))
    return dict(row,lease_token=token)


def dispatch_one(client,factory,retry_seconds=120):
    row=claim(factory,retry_seconds)
    if row is None:return False
    error_type=None;acked=False
    try:
        info=client.publish('srv/'+row['hub_id']+'/cmd',json.dumps(row['payload'],ensure_ascii=False,separators=(',',':'),sort_keys=True),qos=1,retain=False)
        if getattr(info,'rc',0)!=0:raise ConnectionError('Publish not queued')
        info.wait_for_publish(timeout=8)
        if not info.is_published():raise TimeoutError('Broker acknowledgement pending')
        acked=True
    except Exception as error:error_type=type(error).__name__[:40]
    with closing(factory()) as conn,conn,conn.cursor() as cur:
        cur.execute('''UPDATE shipment_hub_command SET last_broker_ack_at=CASE WHEN %s THEN %s ELSE last_broker_ack_at END,
            last_error_type=%s,lease_token=NULL,lease_until=NULL WHERE cmd_id=%s AND lease_token=%s''',
            (acked,datetime.now(timezone.utc),error_type,row['cmd_id'],row['lease_token']))
    return True


def start_dispatcher(client,factory,ready,stop,log):
    def run():
        while not stop.is_set():
            if ready.is_set():
                try:
                    for _ in range(10):
                        if stop.is_set() or not ready.is_set() or not dispatch_one(client,factory):break
                except Exception as error:log('송장 명령 처리 대기',error_type=type(error).__name__)
            stop.wait(5)
    thread=threading.Thread(target=run,name='shipment-command-dispatcher',daemon=True);thread.start();return thread

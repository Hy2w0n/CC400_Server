"""Durable raw telemetry -> optional shipment projection -> commit -> application ACK.

flags are uninterpreted bytes. time_synced=false never produces a measurement time.
Unmatched/untimed records remain queryable in ingest_batch and ingest_record.
Only uniquely matched invoices with trusted timestamps enter legacy sensor_data.
"""
import base64
from contextlib import closing
from datetime import datetime,timedelta,timezone
import hashlib
import json
import os
import ssl
import struct
import time
import threading
from uuid import uuid4

import psycopg2
from psycopg2.extras import Json,RealDictCursor
from node_status import TOPIC as NODE_STATUS_TOPIC,store_status
from hub_arrival import ENABLED as AUTO_ARRIVAL_ENABLED,reconcile_registry
from hub_commands import RESULT_TOPIC,START_TOPIC,handle_result,handle_start,start_dispatcher

MQTT_HOST=os.getenv('MQTT_HOST','mosquitto')
MQTT_PORT=int(os.getenv('MQTT_PORT','8883'))
MQTT_CLIENT_ID=os.getenv('MQTT_CLIENT_ID','coldchain-ingest-pc')
MQTT_TOPIC=os.getenv('MQTT_TOPIC','hub/+/telemetry/+')
MQTT_CLEAN_SESSION=os.getenv('MQTT_CLEAN_SESSION','false').lower()=='true'
CERT_DIR=os.getenv('CERT_DIR','/certs')
DB_DSN=os.getenv('DB_DSN','')
COMMANDS_ENABLED=os.getenv('COMMANDS_ENABLED','false').lower()=='true'
KST=timezone(timedelta(hours=9))
RECORD=struct.Struct('<IhBB')
FIELDS=['seq','temp100','flags','batt']

def log(event,**fields):
    print(datetime.now(KST).strftime('%H:%M:%S'),'[ingest]',event,
          json.dumps(fields,ensure_ascii=False),flush=True)

def kst(epoch):
    return datetime.fromtimestamp(epoch,KST).replace(tzinfo=None)

def device_id(msg):
    return f"{msg['hub_id']}-N{msg['node_id']}"

def decode(msg):
    if not isinstance(msg,dict) or type(msg.get('schema')) is not int or msg['schema']!=1:
        raise ValueError('Unsupported schema')
    for key in ['node_id','seq_from','seq_to']:
        if type(msg.get(key)) is not int or not 0<=msg[key]<=0xffffffff:
            raise ValueError('Invalid sequence/node number')
    if msg['seq_to']<msg['seq_from']:
        raise ValueError('Invalid sequence range')
    if type(msg.get('time_synced')) is not bool:
        raise ValueError('time_synced must be boolean')
    for key in ['t0_epoch','interval_s']:
        if key not in msg or (msg[key] is not None and type(msg[key]) is not int):
            raise ValueError('Clock fields must be present and integer or null')
    if msg['interval_s'] is not None and not 0<msg['interval_s']<=0x7fffffff:
        raise ValueError('Invalid sample interval')
    if msg['t0_epoch'] is not None and not -(2**63)<=msg['t0_epoch']<2**63:
        raise ValueError('Epoch out of range')
    if msg['time_synced']:
        if msg['t0_epoch'] is None or msg['interval_s'] is None:
            raise ValueError('Trusted clock requires a time and interval')
        kst(msg['t0_epoch'])
        kst(msg['t0_epoch']+(msg['seq_to']-msg['seq_from'])*msg['interval_s'])
    for key in ['hub_id','batch_id']:
        value=msg.get(key)
        if not isinstance(value,str) or not value or len(value)>100 or any(ord(c)<32 for c in value):
            raise ValueError('Invalid identifier')
    if any(c in msg['hub_id'] for c in '/+#') or len(device_id(msg))>50:
        raise ValueError('Invalid hub/device identifier')
    invoice=msg.get('invoice_no')
    if invoice is not None and (not isinstance(invoice,str) or not invoice or len(invoice)>100 or '\x00' in invoice):
        raise ValueError('Invalid invoice number')
    if msg.get('fields')!=FIELDS:
        raise ValueError('Record fields mismatch')
    if not isinstance(msg.get('records_b64'),str) or len(msg['records_b64'])>800:
        raise ValueError('Invalid record encoding')
    raw=base64.b64decode(msg['records_b64'],validate=True)
    if not raw or len(raw)%RECORD.size or len(raw)>73*RECORD.size:
        raise ValueError('Expected 1..73 eight-byte records')
    rows=list(RECORD.iter_unpack(raw))
    if len(rows)!=msg['seq_to']-msg['seq_from']+1 or any(r[0]!=msg['seq_from']+i for i,r in enumerate(rows)):
        raise ValueError('Noncontiguous record numbers')
    json.dumps(msg,allow_nan=False)
    return rows

def core_hash(msg):
    # Delivery metadata and invoice enrichment may change on a retry; samples may not.
    core={k:msg[k] for k in ['schema','hub_id','node_id','seq_from','seq_to','time_synced','fields']}
    core['records_hex']=base64.b64decode(msg['records_b64'],validate=True).hex()
    core['t0_epoch']=msg['t0_epoch'] if msg['time_synced'] else None
    core['interval_s']=msg['interval_s'] if msg['time_synced'] else None
    return hashlib.sha256(json.dumps(core,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()

def resolve_shipment(cur,invoice):
    if invoice is None:
        return None,'MISSING_INVOICE'
    cur.execute('SELECT shipment_id FROM public.shipment WHERE shipment_id=%s OR tracking_number=%s ORDER BY shipment_id LIMIT 2',(invoice,invoice))
    rows=cur.fetchall()
    if not rows: return None,'UNKNOWN_INVOICE'
    if len(rows)>1: return None,'AMBIGUOUS_INVOICE'
    return rows[0]['shipment_id'],'MATCHED'

def project_record(cur,row,shipment,received_naive):
    if row['sensor_data_id'] is not None:
        return
    if not row['time_synced']:
        status='NO_MEASUREMENT_TIME';data_id=None
    elif shipment is None:
        status='UNMATCHED_INVOICE';data_id=None
    else:
        cur.execute('''INSERT INTO public.sensor_data
            (device_id,shipment_id,sequence_no,measured_at,received_at,temperature,state)
            VALUES (%s,%s,%s,%s,%s,%s,'UNINTERPRETED')
            ON CONFLICT (device_id,shipment_id,sequence_no) DO NOTHING RETURNING data_id''',
            (row['device_id'],shipment,row['sequence_no'],row['measured_at'],received_naive,row['temperature']))
        inserted=cur.fetchone()
        if inserted:
            data_id=inserted['data_id'];status='PROJECTED'
        else:
            cur.execute('''SELECT data_id,measured_at,temperature FROM public.sensor_data
                WHERE device_id=%s AND shipment_id=%s AND sequence_no=%s FOR UPDATE''',
                (row['device_id'],shipment,row['sequence_no']))
            existing=cur.fetchone()
            same=existing and existing['measured_at']==row['measured_at'] and existing['temperature']==row['temperature']
            if same:
                cur.execute('SELECT flags FROM public.ingest_record WHERE sensor_data_id=%s',(existing['data_id'],))
                same=all(item['flags']==row['flags'] for item in cur.fetchall())
            data_id=existing['data_id'] if same else None
            status='PROJECTED' if same else 'PROJECTION_CONFLICT'
    cur.execute('UPDATE public.ingest_record SET sensor_data_id=%s,projection_status=%s WHERE ingest_record_id=%s',
                (data_id,status,row['ingest_record_id']))

def store(msg,connection_factory=None):
    rows=decode(msg)
    digest=core_hash(msg)
    if connection_factory is None:
        if not DB_DSN: raise RuntimeError('DB_DSN is not configured')
        connection_factory=lambda:psycopg2.connect(DB_DSN,connect_timeout=5)
    identifier=device_id(msg)
    received=datetime.now(timezone.utc)
    with closing(connection_factory()) as conn,conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SET LOCAL statement_timeout='20s'")
            cur.execute("SET LOCAL lock_timeout='10s'")
            cur.execute("INSERT INTO public.device (device_id,status) VALUES (%s,'ACTIVE') ON CONFLICT (device_id) DO NOTHING",(identifier,))
            raw_json=Json(msg,dumps=lambda data:json.dumps(data,allow_nan=False,ensure_ascii=False))
            batch_pk=str(uuid4())
            cur.execute('''INSERT INTO public.ingest_batch
                (ingest_batch_id,hub_id,batch_id,node_id,core_sha256,payload,latest_payload,invoice_no,
                 match_status,time_synced,t0_epoch,interval_s,seq_from,seq_to,record_count,
                 first_received_at,last_received_at,stored_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'MISSING_INVOICE',%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (hub_id,batch_id) DO NOTHING RETURNING ingest_batch_id''',
                (batch_pk,msg['hub_id'],msg['batch_id'],msg['node_id'],digest,raw_json,raw_json,msg.get('invoice_no'),
                 msg['time_synced'],msg['t0_epoch'],msg['interval_s'],msg['seq_from'],msg['seq_to'],len(rows),
                 received,received,received))
            is_new=cur.fetchone() is not None
            cur.execute('SELECT * FROM public.ingest_batch WHERE hub_id=%s AND batch_id=%s FOR UPDATE',(msg['hub_id'],msg['batch_id']))
            batch=cur.fetchone()
            batch_pk=str(batch['ingest_batch_id'])
            if batch['core_sha256'].strip()!=digest:
                raise ValueError('Batch ID reused with different records or clock')
            invoice=batch['invoice_no'] if batch['invoice_no'] is not None else msg.get('invoice_no')
            shipment,match_status=resolve_shipment(cur,invoice)
            invoice_conflict=(batch['invoice_no'] is not None and msg.get('invoice_no') not in (None,batch['invoice_no']))
            if invoice_conflict or (batch['shipment_id'] is not None and shipment!=batch['shipment_id']):
                shipment=batch['shipment_id'];match_status='INVOICE_CONFLICT'
            cur.execute('''UPDATE public.ingest_batch SET latest_payload=%s,invoice_no=%s,shipment_id=%s,
                match_status=%s,last_received_at=%s,receipt_count=receipt_count+%s WHERE ingest_batch_id=%s''',
                (raw_json,invoice,shipment,match_status,received,0 if is_new else 1,batch_pk))
            if is_new:
                for seq,temp100,flags,batt in rows:
                    measured=kst(msg['t0_epoch']+(seq-msg['seq_from'])*msg['interval_s']) if msg['time_synced'] else None
                    projection='NO_MEASUREMENT_TIME' if not msg['time_synced'] else 'UNMATCHED_INVOICE'
                    cur.execute('''INSERT INTO public.ingest_record
                        (ingest_batch_id,device_id,sequence_no,raw_temperature,temperature,flags,battery_raw,
                         time_synced,measured_at,received_at,projection_status)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                        (batch_pk,identifier,seq,temp100,temp100/100,flags,None if batt==255 else batt,
                         msg['time_synced'],measured,received,projection))
                # Unknown battery does not overwrite the last known value.
                if rows[-1][3]!=255:
                    cur.execute('UPDATE public.device SET battery=%s WHERE device_id=%s',(rows[-1][3],identifier))
            cur.execute('SELECT * FROM public.ingest_record WHERE ingest_batch_id=%s ORDER BY sequence_no FOR UPDATE',(batch_pk,))
            stored_rows=cur.fetchall()
            if len(stored_rows)!=len(rows): raise RuntimeError('Incomplete durable batch')
            if match_status!='INVOICE_CONFLICT':
                for row in stored_rows:
                    project_record(cur,row,shipment,received.astimezone(KST).replace(tzinfo=None))
            if is_new:
                cur.execute('UPDATE public.ingest_batch SET stored_at=%s WHERE ingest_batch_id=%s RETURNING stored_at',
                            (datetime.now(timezone.utc),batch_pk))
                stored_at=cur.fetchone()['stored_at']
            else:
                stored_at=batch['stored_at']
    # Transaction committed and connection closed before returning to the ACK path.
    return {'batch_id':msg['batch_id'],'seq_to':msg['seq_to'],'stored_at':int(stored_at.timestamp()),
            'new_records':len(rows) if is_new else 0,'duplicate_records':0 if is_new else len(rows),
            'shipment_id':shipment,'match_status':match_status}

def on_message(client,userdata,message):
    parts=message.topic.split('/')
    result_message=len(parts)==3 and parts[0]=='hub' and parts[2]=='cmd_result'
    start_message=len(parts)==4 and parts[0]=='hub' and parts[2]=='shipment'
    if COMMANDS_ENABLED and (result_message or start_message):
        try:
            if len(message.payload)>65536:raise ValueError('Oversized command event')
            def invalid_event_constant(value):raise ValueError('Nonfinite command event')
            msg=json.loads(message.payload,parse_constant=invalid_event_constant)
            factory=userdata.get('connection_factory') if isinstance(userdata,dict) else None
            if factory is None:
                if not DB_DSN:raise RuntimeError('DB_DSN is required')
                factory=lambda:psycopg2.connect(DB_DSN,connect_timeout=5)
            handler=handle_result if result_message else handle_start
            result=handler(message.topic,msg,factory)
            log('송장 허브 알림 저장 완료',**result)
            return True
        except Exception as error:
            log('송장 허브 알림 처리 대기',error_type=type(error).__name__)
            return False
    if len(parts)==5 and parts[0]=='hub' and parts[2]=='node' and parts[4]=='status':
        try:
            if len(message.payload)>65536:
                raise ValueError('Oversized node status')
            def invalid_status_constant(value):
                raise ValueError('Nonfinite node status')
            msg=json.loads(message.payload,parse_constant=invalid_status_constant)
            factory=userdata.get('connection_factory') if isinstance(userdata,dict) else None
            if factory is None:
                if not DB_DSN:raise RuntimeError('DB_DSN is required')
                factory=lambda:psycopg2.connect(DB_DSN,connect_timeout=5)
            result=store_status(message.topic,msg,message.retain,factory)
            log('로거 status 저장·등록 완료',**result)
            return True
        except Exception as error:
            log('로거 status 처리 실패',error_type=type(error).__name__)
            return False
    if not (len(parts)==4 and parts[0]=='hub' and parts[2]=='telemetry'):
        log('구독 범위 밖 메시지 무시')
        return False
    try:
        if message.retain or len(message.payload)>65536:
            raise ValueError('Retained or oversized telemetry')
        def invalid_constant(value): raise ValueError('Nonfinite JSON number')
        msg=json.loads(message.payload,parse_constant=invalid_constant)
        decode(msg)
        if message.topic!=f"hub/{msg['hub_id']}/telemetry/{msg['node_id']}":
            raise ValueError('Topic and body mismatch')
        factory=userdata.get('connection_factory') if isinstance(userdata,dict) else None
        result=store(msg,factory)
    except Exception as error:
        log('처리 실패; ACK 보류',error_type=type(error).__name__)
        return False
    ack={key:result[key] for key in ['batch_id','seq_to','stored_at']}
    try:
        info=client.publish(f"srv/{msg['hub_id']}/ack",json.dumps(ack),qos=1,retain=False)
        log('DB 저장 완료; ACK 전송 요청',batch_id=msg['batch_id'],new=result['new_records'],
            duplicates=result['duplicate_records'],match_status=result['match_status'],queued=(getattr(info,'rc',0)==0))
    except Exception as error:
        log('DB 저장 완료; ACK 재전송 대기',batch_id=msg['batch_id'],error_type=type(error).__name__)
    return True

def on_connect(client,userdata,flags,reason_code,properties):
    if reason_code!=0:
        log('브로커 접속 거부',reason=str(reason_code));return
    topics=[(MQTT_TOPIC,1),(NODE_STATUS_TOPIC,0)]
    if COMMANDS_ENABLED:topics.extend([(RESULT_TOPIC,1),(START_TOPIC,1)])
    client.subscribe(topics)
    log('브로커 연결; telemetry·로거 status 구독 요청',host=MQTT_HOST,topic=MQTT_TOPIC,status_topic=NODE_STATUS_TOPIC)

def on_subscribe(client,userdata,mid,reason_codes,properties):
    if any(getattr(code,'is_failure',False) for code in reason_codes):
        log('telemetry 구독 거부');return
    log('telemetry·로거 status 구독 완료',host=MQTT_HOST,topic=MQTT_TOPIC,status_topic=NODE_STATUS_TOPIC)
    if COMMANDS_ENABLED and len(reason_codes)==4:
        if isinstance(userdata,dict) and userdata.get('command_ready') is not None:userdata['command_ready'].set()
        log('송장 명령 결과·출하 시작 구독 완료',result_topic=RESULT_TOPIC,start_topic=START_TOPIC)


def on_disconnect(client,userdata,disconnect_flags,reason_code,properties):
    if isinstance(userdata,dict) and userdata.get('command_ready') is not None:userdata['command_ready'].clear()
    log('브로커 연결 종료; 자동 재연결 대기',reason=str(reason_code))


def main():
    import paho.mqtt.client as mqtt
    if not DB_DSN: raise RuntimeError('DB_DSN is required')
    ready=threading.Event();stop=threading.Event()
    client=mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,client_id=MQTT_CLIENT_ID,userdata={'command_ready':ready},
                       clean_session=MQTT_CLEAN_SESSION,protocol=mqtt.MQTTv311)
    client.tls_set(ca_certs=f'{CERT_DIR}/ca.crt',certfile=f'{CERT_DIR}/ingest.crt',
                   keyfile=f'{CERT_DIR}/ingest.key',tls_version=ssl.PROTOCOL_TLS_CLIENT)
    client.reconnect_delay_set(min_delay=1,max_delay=60)
    client.on_connect=on_connect
    client.on_message=on_message
    client.on_subscribe=on_subscribe
    client.on_disconnect=on_disconnect
    if AUTO_ARRIVAL_ENABLED:
        try:log('보관된 허브 입고 상태 대조',results=reconcile_registry(lambda:psycopg2.connect(DB_DSN,connect_timeout=5)))
        except Exception as error:log('허브 입고 상태 대조 대기',error_type=type(error).__name__)
    client.connect_async(MQTT_HOST,MQTT_PORT,keepalive=60)
    thread=start_dispatcher(client,lambda:psycopg2.connect(DB_DSN,connect_timeout=5),ready,stop,log) if COMMANDS_ENABLED else None
    try:client.loop_forever(retry_first_connection=True)
    finally:
        stop.set()
        if thread is not None:thread.join(timeout=2)
        client.disconnect()

if __name__=='__main__':
    try:main()
    except Exception as error:
        log('ingest 시작 실패',error_type=type(error).__name__)
        raise SystemExit(1)

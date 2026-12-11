"""Register discovered nodes from retained/live status without inventing clock or flag semantics."""
from contextlib import closing
from datetime import datetime,timezone
from hashlib import sha256
import json
from psycopg2.extras import Json,RealDictCursor
from hub_arrival import ENABLED as AUTO_ARRIVAL_ENABLED,apply_arrival

REQUIRED=('schema','hub_id','node_id','fw_ver','hw_rev','generation','next_seq','unsent',
          'batt_mv','flags','rtc_epoch','seen_at')
TOPIC='hub/+/node/+/status'


def validate_status(topic,msg):
    if not isinstance(msg,dict) or any(key not in msg for key in REQUIRED):
        raise ValueError('Missing logger status fields')
    if type(msg['schema']) is not int or msg['schema']!=1:
        raise ValueError('Unsupported node status schema')
    hub,node=msg['hub_id'],msg['node_id']
    if not isinstance(hub,str) or not hub or any(ord(c)<32 or c in '/+#' for c in hub):
        raise ValueError('Invalid hub ID')
    if type(node) is not int or not 0<=node<=0xffffffff:
        raise ValueError('Invalid node ID')
    device=f'{hub}-N{node}'
    if len(hub)>50 or len(device)>50 or topic!=f'hub/{hub}/node/{node}/status':
        raise ValueError('Topic and logger identity mismatch')
    matching=msg.get('matching')
    if matching is not None:
        if not isinstance(matching,dict) or not {'invoice_no','state'}<=matching.keys():
            raise ValueError('Invalid matching object')
        invoice=matching['invoice_no']
        if not isinstance(invoice,str) or not invoice or len(invoice)>100 or '\x00' in invoice:
            raise ValueError('Invalid matching invoice')
    def strings_safe(value,depth=0):
        if depth>20:
            raise ValueError('Status nesting is too deep')
        if isinstance(value,str):
            if '\x00' in value:
                raise ValueError('NUL is not supported')
            value.encode('utf-8')
        elif isinstance(value,dict):
            for key,item in value.items():
                strings_safe(key,depth+1);strings_safe(item,depth+1)
        elif isinstance(value,list):
            for item in value:strings_safe(item,depth+1)
    strings_safe(msg)
    canonical=json.dumps(msg,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(',',':'))
    if len(canonical.encode('utf-8'))>65536:
        raise ValueError('Status is too large')
    # generation, flags and all clock values are raw JSON until the protocol types/units are agreed.
    return device,canonical


def store_status(topic,msg,retained,connection_factory):
    device,canonical=validate_status(topic,msg)
    if type(retained) is not bool:
        raise ValueError('Retain flag must be boolean')
    received=datetime.now(timezone.utc)
    fw=msg['fw_ver']
    firmware=fw if isinstance(fw,str) and 0<len(fw)<=30 and not any(ord(c)<32 for c in fw) else None
    digest=sha256(canonical.encode('utf-8')).hexdigest()
    with closing(connection_factory()) as conn,conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SET LOCAL statement_timeout='15s'")
            cur.execute("SET LOCAL lock_timeout='5s'")
            # A pre-existing device keeps all of its fields and measurement/assignment history.
            cur.execute('''INSERT INTO public.device(device_id,firmware_version,status)
                VALUES (%s,%s,'DISCOVERED') ON CONFLICT(device_id) DO NOTHING''',(device,firmware))
            cur.execute('''INSERT INTO public.hub_node_status
                (hub_id,node_id,device_id,first_received_at,last_received_at,last_unretained_at,
                 latest_payload,latest_sha256,latest_retained)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(hub_id,node_id) DO UPDATE SET
                  last_received_at=EXCLUDED.last_received_at,
                  last_unretained_at=COALESCE(EXCLUDED.last_unretained_at,hub_node_status.last_unretained_at),
                  latest_payload=EXCLUDED.latest_payload,latest_sha256=EXCLUDED.latest_sha256,
                  latest_retained=EXCLUDED.latest_retained,receipt_count=hub_node_status.receipt_count+1''',
                (msg['hub_id'],msg['node_id'],device,received,received,None if retained else received,
                 Json(msg,dumps=lambda value:json.dumps(value,ensure_ascii=False,allow_nan=False)),digest,retained))
            arrival=apply_arrival(cur,msg,retained,received) if AUTO_ARRIVAL_ENABLED else {}
    return dict(device_id=device,hub_id=msg['hub_id'],node_id=msg['node_id'],retained=retained,**arrival)

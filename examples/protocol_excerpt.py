"""Exact protocol-only excerpts of server/ingest/ingest.py for offline exercises."""
import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import struct

KST=timezone(timedelta(hours=9))

RECORD=struct.Struct('<IhBB')

FIELDS=['seq','temp100','flags','batt']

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

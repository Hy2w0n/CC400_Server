"""A returning status proves arrival processing, never complete telemetry delivery."""
from contextlib import closing
from datetime import datetime,timezone
import json,os
from psycopg2.extras import Json,RealDictCursor

ENABLED=os.getenv('AUTO_ARRIVAL_ENABLED','false').lower()=='true'

def apply_arrival(cur,msg,retained,received,source='STATUS'):
    matching=msg.get('matching')
    if not isinstance(matching,dict) or matching.get('state')!='returning':return dict(arrival='not_reported')
    cur.execute('SELECT pg_advisory_xact_lock(20261123,182400)')
    cur.execute('''SELECT c.cmd_id,c.shipment_id,c.invoice_no,s.status FROM public.shipment_hub_command c
        JOIN public.shipment s ON s.shipment_id=c.shipment_id
        WHERE c.hub_id=%s AND c.node_id=%s AND c.invoice_no=%s AND c.state='APPLIED'
        AND c.start_received_at IS NOT NULL ORDER BY c.created_at DESC LIMIT 1 FOR UPDATE OF s''',
        (msg['hub_id'],msg['node_id'],matching.get('invoice_no')))
    row=cur.fetchone()
    if row is None:return dict(arrival='unmatched_assignment')
    # Accept explicit evidence for this exact shipment/logger; never infer from missing matching.
    if row['status'] not in ('IN_TRANSIT','ARRIVED','DELIVERED','COMPLETED'):
        return dict(arrival='ineligible_state')
    cur.execute('''INSERT INTO public.shipment_hub_arrival(shipment_id,cmd_id,invoice_no,hub_id,node_id,
        received_at,retained,payload,source) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(shipment_id) DO NOTHING''',
        (row['shipment_id'],row['cmd_id'],row['invoice_no'],msg['hub_id'],msg['node_id'],received,retained,
         Json(msg,dumps=lambda x:json.dumps(x,ensure_ascii=False,allow_nan=False)),source))
    created=cur.rowcount==1
    # Neither actual arrival time nor full record collection is present in this message.
    cur.execute("UPDATE public.shipment SET status='ARRIVED' WHERE shipment_id=%s AND status='IN_TRANSIT'",(row['shipment_id'],))
    return dict(arrival='recorded' if created else 'already_recorded',shipment_id=row['shipment_id'],records_complete='UNKNOWN')

def reconcile_registry(factory):
    from node_status import validate_status
    results=[]
    with closing(factory()) as conn:
        conn.set_session(readonly=True)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT latest_payload,latest_retained,last_received_at FROM public.hub_node_status WHERE latest_payload->'matching'->>'state'='returning'")
            rows=cur.fetchall()
    for row in rows:
        msg=row['latest_payload'];validate_status(f"hub/{msg['hub_id']}/node/{msg['node_id']}/status",msg)
        with closing(factory()) as conn,conn,conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SET LOCAL statement_timeout='15s'");cur.execute("SET LOCAL lock_timeout='5s'")
            results.append(apply_arrival(cur,msg,row['latest_retained'],row['last_received_at'],'REGISTRY_REPLAY'))
    return results

"""Database readiness only. MQTT subscription is verified separately from logs."""
import os,sys
import psycopg2
try:
    with psycopg2.connect(os.environ['DB_DSN'],connect_timeout=5) as conn,conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.ingest_record'),to_regclass('public.hub_node_status'),to_regclass('public.shipment_hub_command'),to_regclass('public.shipment_start_event')")
        if not all(cur.fetchone()):raise RuntimeError('Missing tables')
except Exception:
    sys.exit(1)

import os
if os.getenv('AUTO_ARRIVAL_ENABLED')=='true':
    with psycopg2.connect(os.environ['DB_DSN'],connect_timeout=5) as c,c.cursor() as q:
        q.execute("SELECT to_regclass('public.shipment_hub_arrival') IS NOT NULL,has_table_privilege(current_user,'public.shipment_hub_arrival','INSERT')");assert all(q.fetchone())

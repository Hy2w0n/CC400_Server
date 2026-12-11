"""Check and release one finished shipment's logger assignment."""

from contextlib import closing
from datetime import datetime, timezone
import json
import os
import sys

import psycopg2
from psycopg2.extras import RealDictCursor


def check_record_range(cursor, row, report, final_seq, zero_records=False):
    if report is None:
        return ['허브에서 로거 상태를 먼저 전송하세요.'], None, None

    payload = report['latest_payload']
    last_received = report['last_received_at']
    age = (datetime.now(timezone.utc) - last_received).total_seconds()
    reasons = []
    if report['latest_retained'] or last_received != report['last_unretained_at'] or not 0 <= age <= 180:
        reasons.append('허브에서 새 일반 status를 보내고 3분 안에 다시 실행하세요.')
    if 'matching' in payload:
        reasons.append('허브에서 이전 송장을 종료하고 matching이 빠진 새 status를 보내세요.')
    if type(payload.get('unsent')) is not int or payload['unsent'] != 0:
        reasons.append('허브의 미전송 기록이 남아 있거나 확인되지 않았습니다.')

    cursor.execute('SELECT start_seq,conflict,first_received_at FROM shipment_start_event WHERE cmd_id=%s',
                   (row['cmd_id'],))
    starts = cursor.fetchmany(2)
    next_seq = payload.get('next_seq')
    if len(starts) != 1 or starts[0]['conflict'] or type(next_seq) is not int:
        reasons.append('출하 시작 순번과 허브의 현재 순번을 확인할 수 없습니다.')
        return reasons, None, None

    first_seq = starts[0]['start_seq']
    if zero_records:
        if last_received <= starts[0]['first_received_at']:
            reasons.append('출하 시작 이후에 허브가 보낸 종료 상태가 필요합니다.')
        if next_seq != first_seq:
            reasons.append('출하 시작 순번과 허브의 next_seq가 다릅니다. 누락된 기록이 있는지 확인하세요.')
        cursor.execute("""SELECT
            EXISTS (SELECT 1 FROM sensor_data WHERE shipment_id=%s)
            OR EXISTS (SELECT 1 FROM ingest_batch
                       WHERE shipment_id=%s OR (hub_id=%s AND invoice_no=%s))
            AS has_records""",
            (row['shipment_id'], row['shipment_id'], row['hub_id'], row['invoice_no']))
        if cursor.fetchone()['has_records']:
            reasons.append('이 송장의 수신 배치 또는 측정 기록이 있습니다. 일반 해제 절차를 사용하세요.')
        return reasons, first_seq, None

    last_seq = next_seq - 1 if final_seq is None else final_seq
    if not first_seq <= last_seq < next_seq:
        reasons.append('배송 종료 순번은 출하 시작 순번 이상이며 허브의 현재 next_seq보다 작아야 합니다.')
        return reasons, first_seq, last_seq

    cursor.execute("""SELECT
        count(DISTINCT r.sequence_no) FILTER (WHERE r.sequence_no BETWEEN %s AND %s) AS covered,
        min(r.sequence_no) AS first_stored, max(r.sequence_no) AS last_stored
        FROM ingest_batch b JOIN ingest_record r USING (ingest_batch_id)
        WHERE b.shipment_id=%s AND b.invoice_no=%s AND b.hub_id=%s AND b.node_id=%s
        AND b.match_status='MATCHED'""",
        (first_seq, last_seq, row['shipment_id'], row['invoice_no'], row['hub_id'], row['node_id']))
    stored = cursor.fetchone()
    if stored['covered'] != last_seq - first_seq + 1:
        if final_seq is None:
            reasons.append('출하 시작부터 허브 최신 순번까지 이어지지 않습니다. '
                           '허브의 송장 종료 기록 또는 검증된 당시 RDS 백업에서 종료 순번을 확인하세요.')
        else:
            reasons.append('이 송장의 출하 시작부터 입력한 종료 순번까지 저장 기록이 빠짐없이 있어야 합니다.')
    if final_seq is not None and stored['first_stored'] is not None and (
            stored['first_stored'] < first_seq or stored['last_stored'] > last_seq):
        reasons.append('이 송장에 연결된 기록이 입력한 배송 범위를 벗어납니다. 종료 근거를 확인하세요.')
    return reasons, first_seq, last_seq


def check_assignment(cursor, request):
    cursor.execute("SET LOCAL lock_timeout='5s'")
    cursor.execute("SET LOCAL statement_timeout='12s'")
    cursor.execute('''SELECT latest_payload,latest_retained,last_received_at,last_unretained_at
        FROM hub_node_status WHERE hub_id=%s AND node_id=%s FOR NO KEY UPDATE''',
        (request['hub'], request['node']))
    report = cursor.fetchone()
    cursor.execute('SELECT pg_advisory_xact_lock(20261123,182400)')
    cursor.execute("""SELECT c.cmd_id,c.hub_id,c.node_id,c.invoice_no,c.shipment_id,c.state,
        c.lease_token,s.status AS shipment_status,s.ended_at
        FROM shipment_hub_command c JOIN shipment s USING (shipment_id)
        WHERE c.hub_id=%s AND c.node_id=%s AND c.closed_at IS NULL
          AND c.state IN ('PENDING','APPLIED','CONFLICT') FOR UPDATE OF c,s""",
        (request['hub'], request['node']))
    rows = cursor.fetchmany(2)
    if not rows:
        return {'available': True, 'released': False, 'reasons': []}
    if len(rows) != 1:
        raise ValueError('Ambiguous active assignment')

    row = rows[0]
    cmd_id = str(row['cmd_id'])
    reasons = []
    zero_records = request.get('zero_records', False)
    if row['state'] != 'APPLIED' or row['lease_token'] is not None:
        reasons.append('배정 명령 상태 또는 전송 진행 여부를 확인하세요.')
    if zero_records:
        if (row['shipment_status'] not in ('IN_TRANSIT', 'ARRIVED', 'DELIVERED', 'COMPLETED')
                or request['shipment'] != row['shipment_id'] or request.get('expected_cmd') != cmd_id):
            reasons.append('기록 0건으로 해제할 송장과 배정 상태를 확인하세요.')
    else:
        if row['shipment_status'] not in ('DELIVERED', 'COMPLETED') or row['ended_at'] is None:
            reasons.append('대시보드에서 실제 입고 확인을 저장해 배송완료로 처리하세요.')
        if (not request['manual_arrival'] or request['shipment'] != row['shipment_id']
                or request['ended'] != str(row['ended_at'])):
            reasons.append('해당 송장의 담당자 입고 확인 기록이 필요합니다.')

    range_reasons, first_seq, last_seq = check_record_range(cursor, row, report, request.get('final_seq'), zero_records)
    reasons.extend(range_reasons)
    released = False
    if request.get('apply'):
        expected_cmd = request.get('expected_cmd')
        if request['confirm'] != row['invoice_no'] or (expected_cmd is not None and expected_cmd != cmd_id):
            reasons.append('확인한 송장과 현재 배정이 일치하지 않습니다. 다시 점검하세요.')
        if not reasons:
            cursor.execute('''UPDATE shipment_hub_command SET closed_at=clock_timestamp()
                WHERE cmd_id=%s AND closed_at IS NULL''', (cmd_id,))
            released = cursor.rowcount == 1

    return dict(available=False, cmd_id=cmd_id, invoice=row['invoice_no'],
                shipment_status=row['shipment_status'], eligible=not reasons, released=released,
                first_sequence=first_seq, last_sequence=last_seq, zero_records=zero_records, reasons=reasons)


if __name__ == '__main__':
    with closing(psycopg2.connect(os.environ['DB_DSN'], connect_timeout=5)) as connection:
        with connection, connection.cursor(cursor_factory=RealDictCursor) as cursor:
            result = check_assignment(cursor, json.load(sys.stdin))
    print(json.dumps(result))

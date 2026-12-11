"""Operator tool for releasing a completed assignment after a fresh hub report."""
from pathlib import Path
from contextlib import closing
from datetime import datetime,timezone
import base64,json,subprocess,sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

REMOTE=r'''
import json,os,sys
from datetime import datetime,timezone
import psycopg2
from psycopg2.extras import RealDictCursor
body=json.loads(sys.stdin.read())
with psycopg2.connect(os.environ['DB_DSN']) as c,c.cursor(cursor_factory=RealDictCursor) as q:
    q.execute("SET LOCAL lock_timeout='5s'")
    q.execute("SET LOCAL statement_timeout='12s'")
    q.execute('SELECT * FROM hub_node_status WHERE hub_id=%s AND node_id=%s FOR NO KEY UPDATE',(body['hub'],body['node']))
    n=q.fetchone()
    q.execute('SELECT pg_advisory_xact_lock(20261123,182400)')
    q.execute("""SELECT c.*,s.status AS shipment_status,s.ended_at FROM shipment_hub_command c
        JOIN shipment s USING(shipment_id) WHERE c.hub_id=%s AND c.node_id=%s
        AND c.closed_at IS NULL AND c.state IN ('PENDING','APPLIED','CONFLICT') FOR UPDATE OF c,s""",(body['hub'],body['node']))
    rows=q.fetchall()
    reasons=[]
    if not rows:
        print(json.dumps({'available':True,'reasons':[]},ensure_ascii=False));sys.exit(0)
    if len(rows)!=1:raise RuntimeError('Ambiguous assignment')
    row=rows[0]
    if row['state']!='APPLIED' or row['lease_token'] is not None:reasons.append('배정 명령 상태 또는 전송 진행 여부를 확인하세요.')
    if row['shipment_status'] not in ('DELIVERED','COMPLETED'):reasons.append('대시보드에서 실제 입고 확인을 저장해 배송완료로 처리하세요.')
    if not body.get('manual_arrival') or body.get('shipment')!=row['shipment_id'] or str(row['ended_at'])!=body.get('ended'):
        reasons.append('해당 송장의 담당자 입고 확인 기록이 필요합니다.')
    if n is None:
        reasons.append('허브에서 로거 상태를 먼저 전송하세요.')
    else:
        p=n['latest_payload']
        fresh=(datetime.now(timezone.utc)-n['last_received_at']).total_seconds()
        if n['latest_retained'] or n['last_received_at']!=n['last_unretained_at'] or fresh>180:
            reasons.append('허브에서 새 일반 status를 보내고 3분 안에 다시 실행하세요.')
        if 'matching' in p:reasons.append('허브에서 이전 송장을 종료하고 matching이 빠진 새 status를 보내세요.')
        if type(p.get('unsent')) is not int or p['unsent']!=0:reasons.append('허브의 미전송 기록이 남아 있거나 확인되지 않았습니다.')
        q.execute('SELECT start_seq,conflict FROM shipment_start_event WHERE cmd_id=%s',(row['cmd_id'],))
        starts=q.fetchall()
        if len(starts)!=1 or starts[0]['conflict'] or type(p.get('next_seq')) is not int:
            reasons.append('출하 시작 순번을 명확히 확인할 수 없습니다.')
        else:
            start,end=starts[0]['start_seq'],p['next_seq']-1
            q.execute("""SELECT count(DISTINCT r.sequence_no) AS n FROM ingest_record r JOIN ingest_batch b USING(ingest_batch_id)
                WHERE b.shipment_id=%s AND b.invoice_no=%s AND b.hub_id=%s AND b.node_id=%s
                AND b.match_status='MATCHED' AND r.sequence_no BETWEEN %s AND %s""",
                (row['shipment_id'],row['invoice_no'],body['hub'],body['node'],start,end))
            if end<start or q.fetchone()['n']!=end-start+1:reasons.append('출하 시작부터 허브 최신 순번까지 저장 기록을 확인해야 합니다.')
    released=False
    if body.get('apply') and not reasons and body.get('confirm')==row['invoice_no']:
        q.execute('UPDATE shipment_hub_command SET closed_at=clock_timestamp() WHERE cmd_id=%s AND closed_at IS NULL',(row['cmd_id'],))
        released=q.rowcount==1
    print(json.dumps({'invoice':row['invoice_no'],'shipment_status':row['shipment_status'],
        'eligible':not reasons,'released':released,'reasons':reasons},ensure_ascii=False))
'''

def check(hub,node,apply=False,confirm=''):
    from database import get_backup_connection
    with closing(get_backup_connection()) as c,c.cursor() as q:
        q.execute("""SELECT c.shipment_id,s.ended_at,a.request_id FROM shipment_hub_command c JOIN shipment s USING(shipment_id)
            LEFT JOIN shipment_arrival a USING(shipment_id) WHERE c.hub_id=%s AND c.node_id=%s
            AND c.closed_at IS NULL AND c.state IN ('PENDING','APPLIED','CONFLICT')""",(hub,node))
        rows=q.fetchall()
    if len(rows)>1:raise RuntimeError('진행 중 배정이 여러 개입니다.')
    row=rows[0] if rows else None
    body=dict(hub=hub,node=node,apply=apply,confirm=confirm,manual_arrival=bool(row and row[2]),
              shipment=row[0] if row else None,ended=str(row[1]) if row else None)
    encoded=base64.b64encode(REMOTE.encode()).decode()
    cmd="sudo -n docker exec -i coldchain-aws-ingest python -c "+'"exec(__import__(\'base64\').b64decode(\''+encoded+'\'))"'
    r=subprocess.run(['ssh','-F',str(ROOT/'run_tools/aws/ssh_config'),'coldchain-ec2',cmd],
        input=json.dumps(body).encode(),capture_output=True,timeout=35,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform=='win32' else 0)
    if r.returncode:raise RuntimeError('AWS 점검 연결이 실패했습니다. SSH 허용 IP와 03_STATUS를 확인하세요.')
    return json.loads(r.stdout)

def main():
    node=int(input('로거 ID: ').strip())
    hub=input('허브 ID: ').strip()
    if not hub:raise ValueError('허브 ID를 확인하세요.')
    result=check(hub,node)
    if '--check' in sys.argv:
        print(json.dumps(result,ensure_ascii=False,indent=2));return
    if result.get('available'):
        print('진행 중인 배정이 없습니다. 대시보드에서 새 송장에 지정할 수 있습니다.');return
    print('진행 중 송장',result['invoice'])
    for reason in result.get('reasons',[]):print(reason)
    if not result.get('eligible'):return
    print('배정 해제 조건을 확인했습니다.')
    confirm=input('배정 해제를 실행하려면 위 송장 번호를 그대로 입력하세요. Enter는 취소합니다: ').strip()
    if confirm!=result['invoice']:return
    result=check(hub,node,True,confirm)
    print('배정 해제 완료' if result.get('released') else '해제 조건을 다시 확인하세요.')
    for reason in result.get('reasons',[]):print(reason)
if __name__=='__main__':
    try:main()
    except Exception as e:
        print('점검 실패 ('+type(e).__name__+'). 연결 상태와 입력한 로거 ID를 확인하세요.')
        if type(e) is RuntimeError:print(str(e))
        sys.exit(1)

"""Cold Chain operations with fixed paths and no clipboard dependency."""
from contextlib import closing
from pathlib import Path
import argparse,json,os,shutil,socket,subprocess,sys,urllib.request

ROOT=Path(__file__).resolve().parents[1]
SHARE=ROOT.parent/'ingest'
COMPOSE=SHARE/'compose.cloud-ingest.yml'
PYTHON=ROOT/'venv/Scripts/python.exe'
URL='http://127.0.0.1:8000/dashboard/#ingest-status'
DASHBOARD_URL='http://127.0.0.1:8000/dashboard/#shipments'

def docker_path():
    installed=Path(os.environ.get('LOCALAPPDATA',''))/'Programs/DockerDesktop/resources/bin/docker.exe'
    executable=str(installed) if installed.is_file() else shutil.which('docker')
    if not executable:raise RuntimeError('Docker 실행 파일이 없습니다. Docker Desktop 설치 상태를 확인하세요.')
    return executable

def compose_args(*args):
    if not COMPOSE.is_file():raise RuntimeError('클라우드 ingest 설정 파일이 없습니다. run_tools 폴더를 프로젝트 안에 두세요.')
    return [docker_path(),'compose','--project-directory',str(SHARE),'-f',str(COMPOSE),*args]

def postgres_ready():
    try:
        sys.path.insert(0,str(ROOT))
        from database import get_connection
        with closing(get_connection()) as conn,conn.cursor() as cur:cur.execute('SELECT 1');assert cur.fetchone()[0]==1
        print('PostgreSQL 연결 성공',flush=True);return True
    except Exception:
        print('DB 연결 실패: 현재 저장 대상의 접속 상태를 확인하세요.',flush=True)
        return False

def docker_ready():
    probe=subprocess.run([docker_path(),'info','--format','{{.ServerVersion}}'],capture_output=True,timeout=12)
    if probe.returncode:
        print('Docker 엔진에 연결할 수 없습니다. Docker Desktop을 켜고 준비가 끝난 뒤 다시 실행하세요.',flush=True)
        return False
    return True

def run_foreground(arguments):
    process=subprocess.Popen(arguments,cwd=ROOT)
    try:return process.wait()
    except KeyboardInterrupt:
        try:process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.terminate();process.wait(timeout=5)
        return 0

def dashboard_json():
    with urllib.request.urlopen('http://127.0.0.1:8000/api/ingest-status',timeout=4) as response:
        data=json.load(response)
    if not isinstance(data.get('summary'),dict) or 'records' not in data['summary']:
        raise ValueError('Unexpected dashboard response')
    return data


def cloud_operation(args):
    marker=ROOT/'runtime/aws-ingest.json'
    if not marker.exists():raise RuntimeError('Set runtime/aws-ingest.json before managing ingest.')
    state=json.loads(marker.read_text(encoding='utf-8'))
    if state.get('ingest_location')!='ec2':return None
    if args.action=='ingest-start' and state.get('status')!='active':
        print('AWS 전환 상태를 확인해야 합니다. PC ingest는 자동으로 시작하지 않았습니다.',flush=True)
        return 1
    commands={
        'ingest-start':'sudo -n docker compose -f /opt/coldchain-ingest/compose.aws.yml up -d',
        'status':'sudo -n docker compose -f /opt/coldchain-ingest/compose.aws.yml ps -a',
        'logs':'sudo -n docker compose -f /opt/coldchain-ingest/compose.aws.yml logs -f --tail 30 ingest',
        'ingest-stop':'sudo -n docker compose -f /opt/coldchain-ingest/compose.aws.yml stop ingest',
    }
    command=['ssh','-F',str(ROOT/'run_tools/aws/ssh_config'),'coldchain-ec2',commands[args.action]]
    if args.dry_run:
        print(json.dumps({'action':args.action,'location':'EC2','arguments':command},ensure_ascii=False));return 0
    print('AWS EC2 ingest를 관리합니다. PC Docker는 실행하지 않습니다.',flush=True)
    result=run_foreground(command)
    if args.action=='status':
        print('저장 대상: AWS RDS / coldchain. PC의 기존 DB는 이전 시점 원본입니다.',flush=True)
        try:
            summary=dashboard_json()['summary']
            print('Dashboard 허브 원본: '+str(summary['records'])+'건\n'+URL,flush=True)
        except Exception:print('Dashboard 조회 불가: 02_START_DASHBOARD를 실행하세요.',flush=True)
    if args.action=='ingest-stop' and not result:
        print('AWS ingest를 중지했습니다. 다시 시작할 때까지 DB 저장·ACK가 중단됩니다. AWS 브로커와 RDS는 유지됩니다.',flush=True)
    return result


def main():
    parser=argparse.ArgumentParser(description='Cold Chain 실행 및 상태 확인')
    parser.add_argument('action',choices=['ingest-start','dashboard','status','logs','ingest-stop'])
    parser.add_argument('--dry-run',action='store_true')
    args=parser.parse_args()
    if args.action!='dashboard':
        cloud_result=cloud_operation(args)
        if cloud_result is not None:return cloud_result
    if args.action=='dashboard':
        if not PYTHON.is_file():raise RuntimeError('프로젝트 venv의 Python이 없습니다.')
        command=[str(PYTHON),'-m','uvicorn','app:app','--app-dir',str(ROOT),'--host','127.0.0.1','--port','8000']
    else:
        actions={'ingest-start':['up','-d','--build'],'status':['ps','-a'],'logs':['logs','-f','--tail','30','ingest'],
                 'ingest-stop':['stop','ingest']}
        command=compose_args(*actions[args.action])
    if args.dry_run:
        print(json.dumps({'action':args.action,'arguments':command,'project_root':str(ROOT)},ensure_ascii=False));return 0
    if args.action=='dashboard':
        try:
            with socket.create_connection(('127.0.0.1',8000),timeout=.7):pass
        except OSError:
            if not postgres_ready():return 1
            print('대시보드를 실행합니다. 이 창의 Ctrl+C로 종료합니다.\n'+DASHBOARD_URL,flush=True)
            return run_foreground(command)
        try:
            dashboard_json();print('대시보드가 이미 실행 중입니다.\n'+DASHBOARD_URL,flush=True);return 0
        except Exception:
            print('8000 포트를 다른 프로그램이 사용 중입니다. 기존 프로그램을 임의로 종료하지 않았습니다.',flush=True);return 1
    if not docker_ready():return 1
    if args.action=='ingest-start':
        if not postgres_ready():return 1
        result=run_foreground(command)
        if result:return result
        print('ingest 실행 요청을 마쳤습니다. 03_STATUS로 상태를, 04_LOGS로 구독·저장 로그를 확인하세요.',flush=True)
        return run_foreground(compose_args('ps'))
    if args.action=='status':
        result=run_foreground(command);postgres_ready()
        check="""import os,psycopg2
c=psycopg2.connect(os.environ['DB_DSN'],connect_timeout=5)
q=c.cursor();q.execute('SELECT 1');assert q.fetchone()[0]==1;c.close()
"""
        ingest_probe=subprocess.run([docker_path(),'exec','coldchain-cloud-ingest','python','-c',check],capture_output=True,timeout=12)
        print('ingest 컨테이너의 DB 연결 성공' if not ingest_probe.returncode else 'ingest 컨테이너 DB 확인 실패: 컨테이너 실행 상태와 PostgreSQL을 확인하세요.',flush=True)
        try:
            summary=dashboard_json()['summary']
            print('대시보드 실행 중\n저장 원본: '+str(summary['records'])+'건 / 중복 저장 방지: '+str(summary.get('duplicate_records','확인 불가'))+'건 / 배치 재수신: '+str(summary.get('batch_retries','확인 불가'))+'회\n'+URL,flush=True)
        except Exception:print('대시보드 조회 불가: 02_START_DASHBOARD를 실행하세요.',flush=True)
        return result
    if args.action=='logs':
        print('이 창의 Ctrl+C는 로그 보기만 종료하며 ingest는 계속 실행됩니다.',flush=True)
    result=run_foreground(command)
    if args.action=='ingest-stop' and not result:
        print('PC ingest를 중지했습니다. PostgreSQL·AWS 브로커·별도 대시보드는 종료하지 않습니다.',flush=True)
    return result

if __name__=='__main__':
    try:raise SystemExit(main())
    except Exception as error:
        # Library errors can contain credentials; do not print their raw text.
        print('실행하지 못했습니다 ('+type(error).__name__+'). 프로젝트 경로·Docker Desktop·PostgreSQL 상태를 확인하세요.',flush=True)
        raise SystemExit(1)

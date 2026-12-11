"""Cold Chain 수동 백업 및 격리 복원 검증. 운영 DB 복원/초기화는 제공하지 않습니다."""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid

import psycopg2
from psycopg2 import sql
from database import get_backup_connection, get_local_connection, database_location

ROOT = Path(__file__).resolve().parent
STORE = ROOT / 'backups' / 'database'
RUN_ID = re.compile(r'^\d{8}T\d{6}Z_[0-9a-f]{8}$')

# pythonw hides the scheduler process; also hide each PostgreSQL console tool.
TOOL_PROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0


def now():
    return datetime.now(timezone.utc).isoformat()


def atomic_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, path)


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def run_folder(run_id):
    if not RUN_ID.fullmatch(run_id):
        raise ValueError('올바른 백업 ID를 지정해주세요.')
    path = (STORE / run_id).resolve()
    if path.parent != STORE.resolve():
        raise ValueError('허용되지 않은 백업 경로입니다.')
    return path


@contextmanager
def operation_lock():
    STORE.mkdir(parents=True, exist_ok=True)
    lock = STORE / '.backup.lock'
    token = uuid.uuid4().hex
    try:
        with lock.open('x', encoding='utf-8') as stream:
            json.dump({'pid': os.getpid(), 'token': token, 'started_at': now()}, stream)
    except FileExistsError:
        raise RuntimeError('다른 백업 작업 또는 이전 중단 작업의 잠금이 있습니다. README 안내를 확인해주세요.') from None
    try:
        yield
    finally:
        if lock.exists() and json.loads(lock.read_text(encoding='utf-8')).get('token') == token:
            lock.unlink()


def fingerprint(connection):
    """public 스키마 테이블을 비교합니다. 행 본문은 보고서에 저장하지 않습니다."""
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL TIME ZONE 'UTC'")
        cursor.execute("SET LOCAL extra_float_digits = 3")
        cursor.execute("""SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                          WHERE n.nspname='public' AND c.relkind IN ('r','p') ORDER BY c.relname""")
        tables = [r[0] for r in cursor.fetchall()]
        cursor.execute("""SELECT c.relname,a.attname,format_type(a.atttypid,a.atttypmod),a.attnotnull,
                                 pg_get_expr(d.adbin,d.adrelid),a.attidentity,a.attgenerated
                          FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
                          JOIN pg_namespace n ON n.oid=c.relnamespace
                          LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
                          WHERE n.nspname='public' AND c.relkind IN ('r','p') AND a.attnum>0
                            AND NOT a.attisdropped ORDER BY c.relname,a.attnum""")
        columns = cursor.fetchall()
        cursor.execute("""SELECT c.relname,con.conname,pg_get_constraintdef(con.oid),con.convalidated
                          FROM pg_constraint con JOIN pg_class c ON c.oid=con.conrelid
                          JOIN pg_namespace n ON n.oid=c.relnamespace
                          WHERE n.nspname='public' ORDER BY c.relname,con.conname""")
        constraints = cursor.fetchall()
        cursor.execute("SELECT tablename,indexname,indexdef FROM pg_indexes WHERE schemaname='public' ORDER BY tablename,indexname")
        indexes = cursor.fetchall()
    records = {}
    for table in tables:
        digest, count = hashlib.sha256(), 0
        # 서버 측 커서로 순서가 정규화된 행을 조금씩 읽습니다.
        with connection.cursor(name='check_' + uuid.uuid4().hex) as cursor:
            cursor.execute(sql.SQL('SELECT to_jsonb(t)::text FROM {}.{} t ORDER BY to_jsonb(t)::text COLLATE "C"').format(sql.Identifier('public'), sql.Identifier(table)))
            while True:
                rows = cursor.fetchmany(1000)
                if not rows:
                    break
                for (value,) in rows:
                    encoded = value.encode('utf-8')
                    digest.update(len(encoded).to_bytes(8, 'big'))
                    digest.update(encoded)
                    count += 1
        records[table] = {'rows': count, 'sha256': digest.hexdigest()}
    return {'columns': columns, 'constraints': constraints, 'indexes': indexes, 'tables': records}


def plain(value):
    return json.loads(json.dumps(value, ensure_ascii=False))


def parameters(connection):
    result = dict(connection.get_dsn_parameters())
    result['password'] = connection.info.password
    result['connect_timeout'] = '10'
    return result


def tools_for(connection):
    major = connection.server_version // 10000
    override = os.environ.get('COLDCHAIN_PG_BIN')
    folder = Path(override) if override else Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'PostgreSQL' / str(major) / 'bin'
    result = {}
    for name in ('pg_dump', 'pg_restore'):
        candidate = folder / (name + '.exe')
        executable = str(candidate) if candidate.exists() else shutil.which(name)
        if not executable:
            raise RuntimeError('PostgreSQL 도구가 없습니다. COLDCHAIN_PG_BIN에 bin 폴더를 지정해주세요.')
        output = subprocess.run([executable, '--version'], capture_output=True, text=True, timeout=10, check=True, creationflags=TOOL_PROCESS_FLAGS).stdout
        match = re.search(r'PostgreSQL\)\s+(\d+)', output)
        if not match or int(match.group(1)) != major:
            raise RuntimeError('백업 도구와 DB의 주 버전이 다릅니다.')
        result[name] = executable
    return result


def run_tool(executable, arguments, params):
    # 인증정보는 자식 프로세스의 환경에만 전달합니다. 명령 인자/파일/로그에 넣지 않습니다.
    env = os.environ.copy()
    for key in list(env):
        if key.startswith('PG'):
            env.pop(key)
    for key, name in [('host','PGHOST'),('port','PGPORT'),('user','PGUSER'),('password','PGPASSWORD'),('dbname','PGDATABASE'),('sslmode','PGSSLMODE'),('sslrootcert','PGSSLROOTCERT')]:
        if params.get(key) is not None:
            env[name] = str(params[key])
    env['PGCONNECT_TIMEOUT'] = '10'
    result = subprocess.run([executable, '--no-password', *arguments], env=env, capture_output=True, timeout=900, creationflags=TOOL_PROCESS_FLAGS)
    if result.returncode:
        # 도구의 원문 오류에는 연결 정보가 포함될 수 있어 저장하지 않습니다.
        raise RuntimeError(Path(executable).stem + ' 실행 실패 (종료 코드 ' + str(result.returncode) + '). DB 권한·디스크 공간·연결을 확인해주세요.')
    return bool(result.stderr.strip())


def save_report(folder, report):
    report['updated_at'] = now()
    atomic_json(folder / 'manifest.json', report)
    atomic_json(STORE / 'latest.json', report)
    states = {'pending':'미실행','running':'진행 중','success':'성공','failed':'실패','passed':'검증 통과','not_created':'미생성','removed':'정리 완료'}
    def label(value): return html.escape(states.get(value, str(value)))
    rows = ''.join('<tr><td>' + html.escape(name) + '</td><td>' + str(info['rows']) + '</td></tr>' for name,info in report.get('expected',{}).get('tables',{}).items())
    body = f'''<!doctype html><html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Cold Chain DB 백업 결과</title>
    <style>body{{font:16px/1.8 "Malgun Gothic",sans-serif;background:#f3f6fa;color:#192b43;margin:32px auto;max-width:850px;padding:20px}}main{{background:white;padding:30px;border-radius:16px}}table{{border-collapse:collapse;width:100%}}td,th{{border-bottom:1px solid #ddd;padding:8px;text-align:left}}code{{overflow-wrap:anywhere}}</style><main>
    <h1>DB 백업·복원 확인 결과</h1><p>백업 ID: <code>{html.escape(report['id'])}</code></p>
    <p>백업: <strong>{label(report['backup_status'])}</strong><br>복원 검증: <strong>{label(report['verification_status'])}</strong><br>테스트 DB: {label(report.get('cleanup_status','not_created'))}</p>
    <p>마지막 변경 시각(UTC): {html.escape(report['updated_at'])}</p>
    <table><tr><th>백업 시점 테이블</th><th>기록 수</th></tr>{rows}</table>
    <p>{html.escape(report.get('error',''))}</p><p>검증 범위: public 테이블의 컬럼·기본값·제약조건·인덱스·행 개수·전체 행 내용의 SHA-256 비교.</p>
    <p>소유자·권한·DB 역할과 서버 설정의 복원은 검증 범위에 포함되지 않습니다. 다른 장비에 백업 사본을 보관하는 설정은 아직 연결하지 않았습니다.</p>
    <p>백업 파일은 이 보고서와 같은 폴더의 database.dump입니다. 이 보고서는 저장된 실행 결과이며 자동 갱신되지 않습니다.</p></main></html>'''
    (folder / 'report.html').write_text(body, encoding='utf-8')


def make_backup():
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ_') + uuid.uuid4().hex[:8]
    folder = run_folder(run_id)
    folder.mkdir()
    report = {'id':run_id, 'created_at':now(), 'backup_status':'running', 'verification_status':'pending', 'cleanup_status':'not_created', 'offsite_copy':'not_configured'}
    save_report(folder, report)
    try:
        with closing(get_backup_connection()) as source:
            params, tools = parameters(source), tools_for(source)
            report['database'] = source.info.dbname
            report['database_location'] = database_location()
            report['archive_schema'] = 'public'
            report['server_version'] = source.server_version
            source.set_session(readonly=True, isolation_level='REPEATABLE READ')
            with source.cursor() as cursor:
                cursor.execute('SELECT pg_export_snapshot()')
                snapshot = cursor.fetchone()[0]
            report['expected'] = plain(fingerprint(source))
            partial = folder / 'database.partial'
            warning = run_tool(tools['pg_dump'], ['--format=custom','--schema=public','--snapshot='+snapshot,'--file='+str(partial)], params)
            # 목차 확인은 복원 검증과 구분합니다.
            run_tool(tools['pg_restore'], ['--list',str(partial)], params)
            os.replace(partial, folder / 'database.dump')
            report['archive_sha256'] = sha256(folder / 'database.dump')
            report['archive_bytes'] = (folder / 'database.dump').stat().st_size
            report['tool_warning'] = warning
            report['backup_status'] = 'success'
            report['backup_completed_at'] = now()
    except Exception as error:
        report['backup_status'] = 'failed'
        report['error'] = '백업 실패: ' + type(error).__name__ + '. DB 연결·도구·저장 공간을 확인해주세요.'
        save_report(folder, report)
        raise RuntimeError(report['error']) from None
    save_report(folder, report)
    return report


def check_target(name, source_name):
    if name == source_name or not re.fullmatch(r'cc_verify_[a-f0-9]{24}', name):
        raise ValueError('운영 DB를 복원 대상으로 사용할 수 없습니다.')


def verify(run_id):
    folder = run_folder(run_id)
    report = json.loads((folder / 'manifest.json').read_text(encoding='utf-8'))
    if report.get('id') != run_id or report.get('backup_status') != 'success':
        raise ValueError('완료된 백업만 검증할 수 있습니다.')
    report['verification_status'] = 'running'
    report['verification_started_at'] = now()
    report['cleanup_status'] = 'not_created'
    report.pop('error', None)
    save_report(folder, report)
    created, admin, target = False, None, 'cc_verify_' + uuid.uuid4().hex[:24]
    try:
        archive = folder / 'database.dump'
        if sha256(archive) != report['archive_sha256']:
            raise ValueError('백업 파일 체크섬 불일치')
        admin = get_local_connection()
        admin.autocommit = True
        params, tools = parameters(admin), tools_for(admin)
        check_target(target, admin.info.dbname)
        with admin.cursor() as cursor:
            cursor.execute(sql.SQL('CREATE DATABASE {} TEMPLATE template0').format(sql.Identifier(target)))
        created = True
        report['verification_database'] = target
        report['cleanup_status'] = 'pending'
        save_report(folder, report)
        restored_params = dict(params, dbname=target)
        # Only the unique database created immediately above is adjusted. A schema-filtered
        # pg_dump archive recreates public; older full archives retain their original restore path.
        if report.get('archive_schema') == 'public':
            with closing(psycopg2.connect(**restored_params)) as empty, empty, empty.cursor() as cur:
                cur.execute('DROP SCHEMA public')
        # --create와 --clean을 사용하지 않으며, 이번 실행이 만든 새 DB만 대상으로 합니다.
        warning = run_tool(tools['pg_restore'], ['--dbname='+target,'--exit-on-error','--single-transaction','--no-owner','--no-privileges',str(archive)], restored_params)
        with closing(psycopg2.connect(**restored_params)) as restored:
            restored.set_session(readonly=True, isolation_level='REPEATABLE READ')
            actual = plain(fingerprint(restored))
        report['checks'] = {key:actual[key] == report['expected'][key] for key in ('columns','constraints','indexes','tables')}
        if not all(report['checks'].values()):
            raise ValueError('원본 스냅샷과 복원 데이터 비교 불일치')
        report['restore_tool_warning'] = warning
        report['verification_status'] = 'passed'
        report['verification_completed_at'] = now()
    except Exception as error:
        report['verification_status'] = 'failed'
        report['error'] = '복원 검증 실패: ' + type(error).__name__ + '. 백업 파일·DB 권한·검증 항목을 확인해주세요.'
    finally:
        if created and admin is not None:
            try:
                check_target(target, admin.info.dbname)
                with admin.cursor() as cursor:
                    cursor.execute(sql.SQL('DROP DATABASE {}').format(sql.Identifier(target)))
                report['cleanup_status'] = 'removed'
            except Exception:
                report['cleanup_status'] = 'failed'
        if admin is not None:
            admin.close()
        save_report(folder, report)
    return report


def latest_status():
    path = STORE / 'latest.json'
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'backup_status':'pending','verification_status':'pending'}


def main():
    parser = argparse.ArgumentParser(description='Cold Chain DB 백업·복원 확인')
    sub = parser.add_subparsers(dest='command', required=True)
    backup = sub.add_parser('backup')
    backup.add_argument('--verify', action='store_true')
    restore = sub.add_parser('verify')
    restore.add_argument('backup_id')
    sub.add_parser('status')
    args = parser.parse_args()
    try:
        if args.command == 'status':
            report = latest_status()
        else:
            with operation_lock():
                report = make_backup() if args.command == 'backup' else verify(args.backup_id)
                if args.command == 'backup' and args.verify:
                    report = verify(report['id'])
        for key in ('id','backup_status','verification_status','cleanup_status','error'):
            if key in report: print(key + ': ' + str(report[key]))
        if 'id' in report:
            print('Report:', run_folder(report['id']) / 'report.html')
            for table, value in report.get('expected',{}).get('tables',{}).items():
                print(table + ': ' + str(value['rows']))
        return 1 if report.get('backup_status') == 'failed' or report.get('verification_status') == 'failed' or report.get('cleanup_status') == 'failed' else 0
    except Exception as error:
        # 연결 라이브러리의 원문 예외/DSN은 출력하지 않습니다.
        print('작업 실패 (' + type(error).__name__ + '). backups/database의 결과와 README를 확인해주세요.')
        return 1
    finally:
        if args.command != 'status':
            try:
                from run_tools.sync_backup_status import sync
                sync()
            except Exception:
                print('AWS 상태 전달을 확인하지 못했습니다. 다음 백업 후 다시 시도합니다.')


if __name__ == '__main__':
    sys.exit(main())

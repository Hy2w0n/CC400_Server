"""저장된 백업 기록의 읽기 전용 요약. DB 연결/백업 실행 기능은 없습니다."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re

STORE = Path(__file__).resolve().parent / 'backups' / 'database'
RUN_ID = re.compile(r'^\d{8}T\d{6}Z_[0-9a-f]{8}$')
CHECKS = ('columns', 'constraints', 'indexes', 'tables')


def timestamp(value):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError('invalid date')
    result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if result.tzinfo is None:
        raise ValueError('missing timezone')
    return result.astimezone(timezone.utc).isoformat()


def summarize(folder):
    path = folder / 'manifest.json'
    if path.stat().st_size > 8 * 1024 * 1024:
        raise ValueError('manifest too large')
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('id') != folder.name:
        raise ValueError('invalid manifest')
    backup = data.get('backup_status')
    verification = data.get('verification_status')
    if backup not in ('pending','running','success','failed') or verification not in ('pending','running','passed','failed'):
        raise ValueError('invalid status')
    result = {'id': data['id'], 'backup_status': backup, 'verification_status': verification}
    for name in ('created_at','updated_at','backup_completed_at','verification_started_at','verification_completed_at'):
        result[name] = timestamp(data.get(name))
    if not result['created_at']:
        raise ValueError('missing creation date')
    raw_checks = data.get('checks', {})
    if not isinstance(raw_checks, dict):
        raise ValueError('invalid checks')
    # 재검증 시 남아 있는 과거 성공 표시를 이번 검증 결과로 사용하지 않습니다.
    result['checks'] = {key: raw_checks.get(key) is True if verification == 'passed' else None for key in CHECKS}
    if verification == 'passed' and (not all(result['checks'].values()) or not result['verification_completed_at']):
        raise ValueError('unconfirmed success')
    if verification != 'pending' and not result['verification_started_at']:
        raise ValueError('missing verification start')
    cleanup = data.get('cleanup_status', 'not_created')
    result['cleanup_status'] = cleanup if cleanup in ('not_created','pending','removed','failed') else 'unknown'
    size = data.get('archive_bytes')
    result['archive_bytes'] = size if type(size) is int and size >= 0 else None
    result['archive_available'] = (folder / 'database.dump').is_file()
    result['tool_warning'] = data.get('tool_warning') is True or data.get('restore_tool_warning') is True
    result['offsite_copy'] = 'not_configured' if data.get('offsite_copy') == 'not_configured' else 'unknown'
    tables = data.get('expected', {}).get('tables', {})
    if not isinstance(tables, dict):
        raise ValueError('invalid table counts')
    result['table_counts'] = {name:info['rows'] for name,info in tables.items()
                              if isinstance(info,dict) and type(info.get('rows')) is int and info['rows'] >= 0}
    return result


def read_backup_status():
    shared=os.environ.get('COLDCHAIN_BACKUP_STATUS_DIR')
    if shared:
        return read_shared_status(shared)
    records, unreadable = [], 0
    if STORE.exists():
        for folder in STORE.iterdir():
            if not folder.is_dir() or not RUN_ID.fullmatch(folder.name):
                continue
            try:
                records.append(summarize(folder))
            except (OSError, ValueError, TypeError, AttributeError):
                unreadable += 1
    latest = max(records, key=lambda item:(item['created_at'], item['id']), default=None)
    verified = [item for item in records if item['verification_status'] != 'pending']
    last_verification = max(verified, key=lambda item:(item['verification_started_at'], item['id']), default=None)
    return {'latest_backup': latest, 'last_verification': last_verification,
            'record_count': len(records), 'unreadable_count': unreadable,
            'history_complete': unreadable == 0, 'checked_at': datetime.now(timezone.utc).isoformat()}


def read_shared_status(folder):
    path=Path(folder)/'status.json'
    current=datetime.now(timezone.utc)
    if not path.exists():
        return dict(latest_backup=None,last_verification=None,record_count=0,
            unreadable_count=0,history_complete=False,checked_at=current.isoformat(),
            source={'executor':'서버 담당자 PC'},received_at=None,source_checked_at=None,stale=True)
    try:
        data=json.loads(path.read_text(encoding='utf-8'))
        sampled=datetime.fromisoformat(timestamp(data['checked_at']))
        received=datetime.fromisoformat(timestamp(data['received_at']))
        assert data['source']['database_location']=='rds'
        assert type(data['history_complete']) is bool
        for field in ('latest_backup','last_verification'):
            record=data[field]
            if record is not None:
                assert RUN_ID.fullmatch(record['id'])
                assert record['backup_status'] in ('pending','running','success','failed')
                assert record['verification_status'] in ('pending','running','passed','failed')
                if record['verification_status']=='passed':
                    assert all(record['checks'].get(k) is True for k in CHECKS)
                    assert timestamp(record['verification_completed_at'])
        data['source_checked_at']=sampled.isoformat()
        observed=[sampled,received]
        if data['latest_backup']:
            observed.append(datetime.fromisoformat(timestamp(data['latest_backup']['created_at'])))
        data['stale']=(current-min(observed)).total_seconds()>1800
        data['checked_at']=current.isoformat()
        return data
    except (AssertionError,KeyError,ValueError,TypeError,AttributeError) as error:
        raise OSError('Invalid shared backup summary') from None

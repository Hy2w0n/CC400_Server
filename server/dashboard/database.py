"""Use the active DB explicitly, with credentials encrypted for this Windows user."""
import json
import os
from pathlib import Path
import psycopg2
from run_tools.cloud_profiles import load_profile

TARGET=Path(__file__).resolve().parent/'runtime/aws-ingest.json'


def database_location():
    if os.environ.get('COLDCHAIN_DB_PROFILE_FILE'):return 'rds'
    if not TARGET.exists():return 'local'
    state=json.loads(TARGET.read_text(encoding='utf-8'))
    if state.get('ingest_location')!='ec2':raise RuntimeError('Unexpected DB target')
    if state.get('status')!='active':raise RuntimeError('AWS handoff requires review')
    return 'rds'


def get_connection():
    if os.environ.get('COLDCHAIN_DB_PROFILE_FILE'):
        profile=json.loads(Path(os.environ['COLDCHAIN_DB_PROFILE_FILE']).read_text())
        return psycopg2.connect(**profile)
    # Never fall back to a different DB when the active target is unavailable.
    return psycopg2.connect(**load_profile('dashboard' if database_location()=='rds' else 'local'))


def get_backup_connection():
    if database_location() != 'rds':
        raise RuntimeError('Check runtime/aws-ingest.json before running RDS backups.')
    return psycopg2.connect(**load_profile('backup'))


def get_local_connection():
    # Only backups/isolated restore verification and explicit legacy inspection use this.
    return psycopg2.connect(**load_profile('local'))

"""Register PostgreSQL profiles on the Windows PC that will run the tools."""
from argparse import ArgumentParser
from contextlib import closing
from getpass import getpass
from pathlib import Path
import sys

import psycopg2

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from db_backup import tools_for
from run_tools.cloud_profiles import save_profile


def entered(label, default=None):
    prompt = f"{label} [{default}] " if default else f"{label} "
    value = input(prompt).strip() or default
    if not value:
        raise ValueError(f"{label} 입력이 필요합니다.")
    return value


def password(label):
    value = getpass(label)
    if not value:
        raise ValueError("비밀번호를 입력하세요.")
    return value


def rds_profile(default_user):
    host = entered("RDS 엔드포인트")
    if not host.endswith(".rds.amazonaws.com"):
        raise ValueError("RDS 콘솔에 표시된 AWS 엔드포인트를 입력하세요.")
    ca = Path(entered("RDS CA 인증서 파일의 전체 경로").strip('"')).expanduser().resolve(strict=True)
    return dict(host=host, port=5432, dbname="coldchain",
                user=entered("RDS 접속 사용자", default_user),
                password=password("RDS 비밀번호 (입력은 화면에 표시되지 않습니다) "),
                connect_timeout=8, sslmode="verify-full", sslrootcert=str(ca))


def local_profile():
    port = int(entered("로컬 복원 검사용 PostgreSQL 포트", "5432"))
    return dict(host="127.0.0.1", port=port, dbname="postgres",
                user=entered("로컬 복원 검사용 PostgreSQL 사용자", "postgres"),
                password=password("로컬 PostgreSQL 비밀번호 (입력은 화면에 표시되지 않습니다) "),
                connect_timeout=8)


def check_rds(profile, backup):
    with closing(psycopg2.connect(**profile)) as conn, conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.shipment') IS NOT NULL")
        if not cur.fetchone()[0]:
            raise ValueError("접속한 DB에서 배송 테이블을 확인할 수 없습니다.")
        if backup:
            cur.execute("""SELECT count(*) FILTER (WHERE NOT has_table_privilege(c.oid,'SELECT'))
                         FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                         WHERE n.nspname='public' AND c.relkind IN ('r','p')""")
            if cur.fetchone()[0]:
                raise ValueError("RDS 백업 계정의 public 테이블 SELECT 권한을 확인하세요.")
            tools_for(conn)
        return conn.server_version // 10000


def check_local(profile, major):
    with closing(psycopg2.connect(**profile)) as conn, conn.cursor() as cur:
        if conn.server_version // 10000 != major:
            raise ValueError(f"복원 검사용 로컬 PostgreSQL의 주 버전을 RDS와 같은 {major}로 맞추세요.")
        cur.execute("SELECT rolcreatedb OR rolsuper FROM pg_roles WHERE rolname=current_user")
        if not cur.fetchone()[0]:
            raise ValueError("로컬 검증 계정에 시험 DB 생성 권한(CREATEDB)이 필요합니다.")
        tools_for(conn)


def main():
    parser = ArgumentParser()
    parser.add_argument("--dashboard", action="store_true", help="선택 사항인 PC 대시보드의 별도 RDS 계정을 등록합니다.")
    args = parser.parse_args()
    if not sys.stdin.isatty():
        raise ValueError("Windows 터미널에서 직접 실행하세요.")
    if args.dashboard:
        profile = rds_profile("cc400_aws_dashboard")
        check_rds(profile, backup=False)
        save_profile("dashboard", profile)
        print("PC 대시보드 프로필 등록 완료")
    else:
        backup = rds_profile("coldchain_backup_reader")
        major = check_rds(backup, backup=True)
        local = local_profile()
        check_local(local, major)
        save_profile("backup", backup)
        save_profile("local", local)
        print("RDS 백업 및 로컬 복원 검증 프로필 등록 완료")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, RuntimeError, psycopg2.Error) as error:
        if isinstance(error, psycopg2.Error):
            print("접속 확인 실패. 엔드포인트, 포트, 인증서, 방화벽, 계정을 확인하세요.", file=sys.stderr)
        else:
            print(str(error), file=sys.stderr)
        sys.exit(1)

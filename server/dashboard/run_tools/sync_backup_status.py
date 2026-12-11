"""Publish backup summaries over the existing authenticated SSH connection."""
from pathlib import Path
import base64,json,os,subprocess,sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

def sync():
    from backup_status import read_backup_status
    from database import database_location
    data=read_backup_status()
    data["source"]={"executor":"서버 담당자 PC","database_location":database_location(),
                    "archive_location":"서버 담당자 PC의 backups/database"}
    encoded=base64.b64encode(json.dumps(data,ensure_ascii=False).encode()).decode()
    code=r"""
import base64,json,os,pathlib,tempfile
from datetime import datetime,timezone
data=json.loads(base64.b64decode(PAYLOAD))
assert isinstance(data['source'],dict)
assert data['source']['database_location']=='rds'
folder=pathlib.Path('/opt/coldchain-dashboard/backup-status')
folder.mkdir(mode=0o755,exist_ok=True)
target=folder/'status.json'
if target.exists():
    previous=json.loads(target.read_text())
    if previous['checked_at']>data['checked_at']:
        print('A newer result is already stored');raise SystemExit(0)
data['received_at']=datetime.now(timezone.utc).isoformat()
fd,name=tempfile.mkstemp(dir=folder)
try:
    with os.fdopen(fd,'w') as stream:
        json.dump(data,stream,ensure_ascii=False)
    os.chmod(name,0o644)
    os.replace(name,target)
finally:
    if os.path.exists(name):os.unlink(name)
print('AWS backup summary updated')
"""
    args=["ssh","-F",str(ROOT/"run_tools/aws/ssh_config"),"coldchain-ec2","sudo -n python3 -"]
    result=subprocess.run(args,input=("PAYLOAD="+repr(encoded)+"\n"+code).encode(),
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=25,
        creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
    outcome={"success":result.returncode==0,"sampled_at":data["checked_at"]}
    log=ROOT/"runtime/backup-status-sync.json"
    tmp=log.with_suffix(".tmp")
    tmp.write_text(json.dumps(outcome),encoding="utf-8")
    os.replace(tmp,log)
    if result.returncode:
        raise RuntimeError("AWS summary upload failed")
    return outcome

if __name__=="__main__":
    try:
        sync();print("AWS 백업 상태 전달 완료")
    except Exception as error:
        print("AWS 백업 상태 전달 실패 ("+type(error).__name__+")")
        sys.exit(1)

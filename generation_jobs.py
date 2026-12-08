"""One durable generation job at a time; no paid retries after an uncertain restart."""
import json, os, subprocess, sys, time, uuid
from pathlib import Path
ROOT=Path(__file__).resolve().parent
JOB=ROOT/'state/generation.json'
def read():
    job=json.loads(JOB.read_text(encoding='utf8')) if JOB.exists() else None
    if job and job['status']=='running' and os.name=='posix' and time.time()-job['started_at']>20:
        pid=job.get('pid')
        try:
            cmd=Path('/proc')/str(pid)/'cmdline'
            alive=pid and b'menu_ai.py' in cmd.read_bytes()
        except OSError:alive=False
        if not alive:
            job.update(status='failed',error='WorkerStopped');write(job)
    return job

def write(job):
    JOB.parent.mkdir(exist_ok=True);tmp=JOB.with_suffix('.tmp');tmp.write_text(json.dumps(job,ensure_ascii=False,indent=2),encoding='utf8');os.replace(tmp,JOB)

def start(cycle,scheduled=False):
    previous=read()
    if previous and previous['status']=='running':return False
    if previous and time.time()-previous['started_at']<300:return False
    job={'id':time.strftime('%Y%m%d%H%M%S',time.gmtime())+uuid.uuid4().hex[:6],'cycle':cycle,'scheduled':scheduled,'status':'running','started_at':time.time(),'notified':False}
    write(job)
    try:
        with (ROOT/'state/generation.log').open('ab') as log:
            # argv list: no shell, no prompts or credentials in process arguments.
            subprocess.Popen([sys.executable,str(ROOT/'menu_ai.py'),'--job',str(JOB)],cwd=str(ROOT),stdout=log,stderr=log,stdin=subprocess.DEVNULL)
    except OSError:
        job.update(status='failed',error='SpawnError');write(job);raise RuntimeError('Could not start generation') from None
    return True

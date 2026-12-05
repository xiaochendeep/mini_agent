"""Runs ONLY inside an unprivileged offline sandbox Pod. Protocol over exec stdin."""
from __future__ import annotations
import json
import os
from pathlib import Path
import resource
import signal
import subprocess
import sys
import tempfile
from .files import restore, snapshot, safe_name


def main():
    request = json.loads(sys.stdin.readline(100 * 1024 * 1024))
    root = Path('/workspace')
    restore(root, request['files'])
    cwd = request.get('cwd', '.')
    if cwd != '.':
        cwd = safe_name(cwd)
    work = (root / cwd).resolve()
    if not work.is_relative_to(root):
        raise ValueError('Invalid cwd')
    resource.setrlimit(resource.RLIMIT_NPROC, (128,128))
    resource.setrlimit(resource.RLIMIT_FSIZE, (64*1024*1024,64*1024*1024))
    resource.setrlimit(resource.RLIMIT_NOFILE, (256,256))
    # Output is disk-bounded; never buffer an unbounded communicate() result.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        proc = subprocess.Popen(['/bin/bash','--noprofile','--norc','-c',request['command']],cwd=work,
                                stdin=subprocess.DEVNULL,stdout=out,stderr=err,start_new_session=True,
                                env={'PATH':'/usr/local/bin:/usr/bin:/bin','HOME':'/workspace','TMPDIR':'/tmp',
                                     'LANG':'C.UTF-8','PYTHONDONTWRITEBYTECODE':'1','PIP_NO_INDEX':'1','npm_config_offline':'true'})
        timed_out=False
        try:
            proc.wait(timeout=min(float(request.get('timeout',60)),120))
        except subprocess.TimeoutExpired:
            timed_out=True
        finally:
            try: os.killpg(proc.pid,signal.SIGKILL)
            except ProcessLookupError: pass
            proc.wait()
        # The container has its own PID namespace. Reap detached descendants too.
        import time
        def live_descendants():
            live=[]
            for p in Path('/proc').iterdir():
                if not p.name.isdigit() or int(p.name) in {1,os.getpid()}:continue
                try:state=(p/'stat').read_text().rsplit(') ',1)[1].split()[0]
                except (FileNotFoundError,ProcessLookupError):continue
                if state!='Z':live.append(int(p.name))
            return live
        for attempt in range(20):
            others=live_descendants()
            if not others:break
            for pid in others:
                try:os.kill(pid,signal.SIGKILL)
                except ProcessLookupError:pass
            time.sleep(.025)
        if live_descendants():raise RuntimeError('Unable to confirm descendant termination; destroy this Pod')
        out.seek(0);err.seek(0)
        result={'exit_code':124 if timed_out else proc.returncode,'stdout':out.read(65536).decode(errors='replace'),
                'stderr':err.read(65536).decode(errors='replace'),'backend':'sandbox'}
    result['files']=snapshot(root) if result['exit_code']==0 else request['files']
    print(json.dumps(result))


if __name__=='__main__': main()

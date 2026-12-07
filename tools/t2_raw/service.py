"""Authenticated, job-neutral FEMM launcher. Neither geometry nor answers are generated here."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import stat
import threading

from .wine_runtime import WineRuntime

MODEL_NAME = re.compile(r"[A-Za-z0-9_.-]{1,105}\.fee\Z")
MAX_MODELS = 128
MAX_JOBS = 72


def save(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n')
    tmp.replace(path)


def pathsafe(ws, name, suffix):
    if not isinstance(name,str) or not name or len(name)>350 or any(ord(c)<32 for c in name) or '\\' in name:
        raise ValueError('Expected a regular relative file in the current workspace.')
    rel=PurePosixPath(name)
    if rel.is_absolute() or rel.suffix.lower()!=suffix or '..' in rel.parts or len(rel.parts)>8:
        raise ValueError('Expected a regular relative file in the current workspace.')
    path=ws
    for part in rel.parts:
        path=path/part
        try: vf=path.lstat()
        except FileNotFoundError as exc: raise ValueError('Work file not found.') from exc
        if stat.S_ISLNK(vf.st_mode):
            raise ValueError('Symlink work files are not allowed.')
    vf=path.lstat()
    if not stat.S_ISREG(vf.st_mode) or vf.st_nlink!=1 or not path.resolve().is_relative_to(ws):
        raise ValueError('Unsafe work file.')
    return path


@contextmanager
def safe_dir(ws, parts):
    flags=os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd=os.open(ws,flags)
    try:
        for part in parts:
            nxt=os.open(part,flags,dir_fd=fd)
            os.close(fd)
            fd=nxt
        yield fd
    finally:
        os.close(fd)


def digest(ws,path,cap):
    parts=path.relative_to(ws).parts
    with safe_dir(ws, parts[:-1]) as parent:
        fd=os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,dir_fd=parent)
    with os.fdopen(fd,'rb') as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or not 0<st.st_size<=cap:
            raise ValueError('Output missing or too large.')
        h=hashlib.sha256()
        total=0
        for part in iter(lambda: f.read(1<<20),b''):
            total+=len(part)
            if total>cap: raise ValueError('Output exceeds maximum allowed size.')
            h.update(part)
        return h.hexdigest()


def inventory(ws):
    items={}
    try:
        with safe_dir(ws,('out','models')) as d:
            names=os.listdir(d)
    except OSError:
        return items
    for candidate in names[:MAX_MODELS*3]:
        if not MODEL_NAME.fullmatch(candidate) or len(items)>=MAX_MODELS: continue
        name=f'out/models/{candidate}'
        try:
            fee=pathsafe(ws,name,'.fee')
            res=pathsafe(ws,str(PurePosixPath(name).with_suffix('.res')),'.res')
            items[name]={'fee_sha256':digest(ws,fee,32<<20),'res_sha256':digest(ws,res,160<<20)}
        except (OSError,ValueError):
            pass
    return items


class RawFemmService:
    def __init__(self, workspace: Path, private: Path):
        self.ws=workspace.resolve(strict=True)
        self.private=private.resolve()
        self.private.mkdir(parents=True,exist_ok=False,mode=0o700)
        self.runtime=WineRuntime(self.ws,self.private/'wine-runtime')
        self.key='local-raw-femm-'+secrets.token_urlsafe(24)
        self.ledger={}
        self.tainted=set()
        self.jobs=0
        self.lock=threading.Lock()
        self.server=ThreadingHTTPServer(('127.0.0.1',0),self.handler())
        self.server.daemon_threads=True
        self.port=self.server.server_address[1]
        self.url=f'http://127.0.0.1:{self.port}'
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self,*_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.runtime.close()

    def run(self,name):
        with self.lock:
            if self.jobs>=MAX_JOBS: raise ValueError('FEMM job budget exhausted.')
            source=pathsafe(self.ws,name,'.lua')
            before=inventory(self.ws)
            start_digest=digest(self.ws,source,2<<20)
            self.jobs+=1
            job_id=f"job-{self.jobs:03d}"
            result=self.runtime.run(source,timeout=315)
            try: end_digest=digest(self.ws,source,2<<20)
            except (OSError,ValueError): end_digest=None
            after=inventory(self.ws)
            new=[]
            for key, expected in list(self.ledger.items()):
                if any(after.get(key,{}).get(k)!=expected[k] for k in ('fee_sha256','res_sha256')):
                    self.tainted.add(key)
                    del self.ledger[key]
            if result['exit']==0 and start_digest==end_digest:
                for key, hashes in after.items():
                    if key not in before and key not in self.tainted and key not in self.ledger:
                        self.ledger[key]={**hashes,'job_id':job_id}
                        new.append(key)
            public={'job_id':job_id,'exit':result['exit'],'error':result.get('error'),
                    'stdout_tail':str(result.get('stdout_tail') or '')[-3200:],'models':new}
            if start_digest!=end_digest:
                public.update(exit=1,error='Lua input changed during the job; results were not registered.')
            save(self.private/'provenance.json',self.ledger)
            save(self.private/(job_id+'.json'),{**public,'script':name,'input_sha256':start_digest,
                 'elapsed_s':result.get('elapsed_s'),'tainted_models':sorted(self.tainted)})
            return public

    def handler(self):
        service=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*_): pass

            def reply(self,status,obj):
                body=json.dumps(obj,ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                try: self.wfile.write(body)
                except OSError: pass

            def do_POST(self):
                if self.path!='/run': return self.reply(404,{'error':'Use POST /run.'})
                if not hmac.compare_digest(self.headers.get('Authorization',''),'Bearer '+service.key):
                    return self.reply(403,{'error':'Missing local FEMM capability.'})
                self.connection.settimeout(15)
                try:
                    n=int(self.headers.get('Content-Length','0'))
                    if not 0<n<=4096: raise ValueError('Invalid request size.')
                    p=json.loads(self.rfile.read(n))
                    if type(p) is not dict or set(p)!={'script'}: raise ValueError('Expected JSON with one script path.')
                    answer=service.run(p['script'])
                    self.reply(200,answer)
                except (ValueError,OverflowError) as exc:
                    self.reply(400,{'error':str(exc)})
                except Exception as exc:
                    with (service.private/'errors.log').open('a') as f:
                        f.write(f'{type(exc).__name__}: {exc}\n')
                    self.reply(502,{'error':'FEMM launcher infrastructure error; no models registered.'})
        return Handler

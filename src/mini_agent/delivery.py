"""Evidence-backed session references, separate from model context summaries."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit
from .types import utc_now_iso
from .hooks import AgentHook


class DeliveryStore:
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as db:
            db.execute('CREATE TABLE IF NOT EXISTS refs(id TEXT PRIMARY KEY, session TEXT NOT NULL, run TEXT, category TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, location TEXT NOT NULL, provenance TEXT NOT NULL, status TEXT NOT NULL, created TEXT NOT NULL, hidden INTEGER NOT NULL DEFAULT 0)')
    def db(self):
        db=sqlite3.connect(self.path,timeout=30);db.row_factory=sqlite3.Row;return db
    def add(self,session,category,kind,title,location,provenance,run=None,status='available'):
        if category not in {'output','source'}:raise ValueError('Invalid category')
        if kind=='url':
            u=urlsplit(location)
            if u.scheme not in {'http','https'} or not u.netloc or u.username or u.password:raise ValueError('Only http(s) links without credentials are allowed')
        ident='ref_'+hashlib.sha256(json.dumps([session,category,kind,location,run,provenance]).encode()).hexdigest()[:24]
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO refs VALUES(?,?,?,?,?,?,?,?,?,?,0)',(ident,session,run,category,kind,title[:250],location,provenance,status,utc_now_iso()))
        return ident
    def list(self,session):
        with self.db() as db:return [dict(x) for x in db.execute('SELECT * FROM refs WHERE session=? AND hidden=0 ORDER BY created,id',(session,))]
    def hide(self,session,ident):
        with self.db() as db:db.execute('UPDATE refs SET hidden=1 WHERE id=? AND session=?',(ident,session))
    def interrupt(self,session,run):
        with self.db() as db:db.execute("UPDATE refs SET status='incomplete' WHERE session=? AND run=? AND category='output'",(session,run))
    def legacy(self,session):
        for run in session.runs:
            for f in run.generated_files:
                if f.get('download_url'):
                    self.add(session.session_id,'output','file',f.get('filename','文件'),f['download_url'],'tool',run.run_id,
                             'available' if run.status=='completed' else 'incomplete')


class DeliveryHook(AgentHook):
    def __init__(self,store,session):self.store,self.session=store,session
    async def on_tool_end(self,ctx,run_id,step_index,execution):
        if execution.is_error:return
        try: result=json.loads(execution.output)
        except (ValueError,TypeError):return
        if isinstance(result,dict):
            if result.get('download_url') and result.get('filename'):
                self.store.add(self.session,'output','file',result['filename'],result['download_url'],'tool',run_id)
            refs=result.get('references',[])
            if isinstance(refs,list):
                for ref in refs:
                    if not isinstance(ref,dict):continue
                    try:self.store.add(self.session,ref.get('category','source'),ref.get('kind','url'),ref.get('title','来源'),ref['location'],'tool',run_id)
                    except (ValueError,KeyError):pass
        # MCP text JSON may contain real source URLs; only inspect explicit URL fields,
        # never infer citations by scraping free-form model prose.
        def walk(value):
            if isinstance(value,dict):
                for k,v in value.items():
                    if k in {'html_url','url','web_url'} and isinstance(v,str) and v.startswith(('https://','http://')):
                        try:self.store.add(self.session,'source','url',value.get('title',value.get('name',v)),v,'tool',run_id)
                        except ValueError:pass
                    elif isinstance(v,(list,dict)):walk(v)
            elif isinstance(value,list):
                for v in value:walk(v)
        walk(result)

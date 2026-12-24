"""Durable triage ledger. Each mutation has its own short SQLite transaction."""
from __future__ import annotations
from contextlib import contextmanager
from datetime import datetime,timezone,timedelta
import json
import os
from pathlib import Path
import sqlite3
import uuid
from .project_catalog import canonical_json,sha256

DB_REL='.second-brain-state/triage.sqlite3'
STATES={'awaiting_commit','ready','running','retry','deferred','completed','pending_review','skipped','invalidated','suspended'}


# Older version-one ledgers have the same tables without these indexes. JSON
# expressions tolerate an unreadable unrelated historic row during migration.
EVIDENCE_PATH_SQL = "CASE WHEN json_valid(data) THEN json_extract(data,'$.path') END"
REVIEW_ID_SQL = "CASE WHEN json_valid(data) THEN json_extract(data,'$.review_id') END"
_JOB_REASON = "CASE WHEN json_valid(data) THEN json_extract(data,'$.reason') END"
_LEASE_STATES = "state IN ('ready','retry','deferred')"


def _ensure_lookup_indexes(db):
    # Publish the marker index last in a single transaction. A reader opening
    # an existing indexed ledger never requests a SQLite writer reservation.
    marker = 'triage_job_lease_order_v1'
    if db.execute("SELECT 1 FROM sqlite_schema WHERE type='index' AND name=?", (marker,)).fetchone():
        return
    db.execute('BEGIN IMMEDIATE')
    for ddl in (
        f'CREATE INDEX IF NOT EXISTS triage_job_evidence_v1 ON jobs({EVIDENCE_PATH_SQL},state,{REVIEW_ID_SQL})',
        f'CREATE INDEX IF NOT EXISTS triage_job_state_reason_v1 ON jobs(state,{_JOB_REASON},created)',
        'CREATE INDEX IF NOT EXISTS triage_proposal_job_v1 ON proposals(job_id)',
        f'CREATE INDEX IF NOT EXISTS triage_proposal_path_v1 ON proposals({EVIDENCE_PATH_SQL}) WHERE active=1',
        f'CREATE INDEX IF NOT EXISTS triage_proposal_review_v1 ON proposals({REVIEW_ID_SQL}) WHERE active=1',
        'CREATE INDEX IF NOT EXISTS triage_request_window_v1 ON requests(created,tokens)',
        f'CREATE INDEX IF NOT EXISTS {marker} ON jobs(created,job_id,lane,not_before) WHERE {_LEASE_STATES}',
    ):
        db.execute(ddl)


def utcnow():
    return datetime.now(timezone.utc)


def timestamp(value):
    if not isinstance(value,datetime) or value.tzinfo is None:
        raise ValueError('timezone_required')
    return value.timestamp()


class TriageStore:
    def __init__(self,root:Path):
        self.root=Path(root).resolve(); self.path=self.root/DB_REL
        if self.path.parent.is_symlink() or self.path.is_symlink():
            raise ValueError('unsafe_triage_state_path')
        self.path.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        os.chmod(self.path.parent,0o700)
        # Only SQLite may open/close a live database: a raw close() releases
        # every POSIX database lock held by this process, including other threads.
        with self.connection() as db:
            os.chmod(self.path,0o600)
            version=db.execute('PRAGMA user_version').fetchone()[0]
            if version==1:
                _ensure_lookup_indexes(db)
                return
            if version!=0:raise ValueError('unsupported_triage_schema')
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
                CREATE TABLE IF NOT EXISTS jobs(job_id TEXT PRIMARY KEY,data TEXT NOT NULL,state TEXT NOT NULL,lane TEXT NOT NULL,created REAL NOT NULL,not_before REAL NOT NULL DEFAULT 0,lease_token TEXT NOT NULL DEFAULT '',lease_until REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS requests(request_id TEXT PRIMARY KEY,created REAL NOT NULL,tokens INTEGER NOT NULL,settled INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS proposals(proposal_id TEXT PRIMARY KEY,job_id TEXT NOT NULL,data TEXT NOT NULL,active INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS outbox(notice_id TEXT PRIMARY KEY,review_id TEXT NOT NULL,proposal_id TEXT NOT NULL,state TEXT NOT NULL,data TEXT NOT NULL,not_before REAL NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS attempts(attempt_id TEXT PRIMARY KEY,notice_id TEXT NOT NULL,state TEXT NOT NULL,data TEXT NOT NULL);
                PRAGMA user_version=1;
            ''')
            _ensure_lookup_indexes(db)

    @contextmanager
    def connection(self):
        # Canonical apply fences the lease through a Git commit. Other writers
        # must tolerate that bounded work rather than failing after five seconds.
        db=sqlite3.connect(self.path,timeout=30)
        db.row_factory=sqlite3.Row
        db.execute('PRAGMA busy_timeout=30000')
        try:
            with db:
                yield db
        finally:
            db.close()

    @contextmanager
    def transaction(self):
        with self.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            yield db

    def _job(self,row):
        if row is None:
            return None
        data=json.loads(row['data'])
        data.update({k:row[k] for k in ('job_id','state','lane','not_before','lease_token','lease_until')})
        return data

    @staticmethod
    def _job_id(job):
        identity={k:job.get(k,'') for k in ('path','review_id','raw_path','input_fingerprint','catalog_sha256','model','policy_version')}
        if job.get('classification_revision'):identity['classification_revision']=job['classification_revision']
        identity['candidate_fingerprints']=job.get('candidate_fingerprints',job.get('candidate_hashes',{}))
        if not job.get('path','').startswith('reviews/'):
            identity['review_id']=''
        return sha256(canonical_json(identity).encode())

    @contextmanager
    def reconciliation_lookup(self):
        """Use one read connection for a batch without holding a writer reservation."""
        with self.connection() as db:
            def known(job):
                # Existing intents are recovered separately using their own receipts.
                return db.execute("SELECT 1 FROM jobs WHERE job_id=?", (self._job_id(job),)).fetchone() is not None

            def owned(_root, path):
                row = db.execute("SELECT value FROM state WHERE key=?", ('owned_metadata:' + path,)).fetchone()
                return json.loads(row[0]) if row else {}

            yield known, owned

    def prepare(self,job:dict,baseline_rev:str)->dict:
        job_id=self._job_id(job)
        data={**job,'job_id':job_id,'baseline_rev':baseline_rev,'commit_rev':'','attempt_count':0,'passage_results':{},'reason':''}
        with self.transaction() as db:
            db.execute('INSERT OR IGNORE INTO jobs(job_id,data,state,lane,created) VALUES(?,?,?,?,?)',(job_id,canonical_json(data),'awaiting_commit',job.get('lane','fresh'),utcnow().timestamp()))
            return self._job(db.execute('SELECT * FROM jobs WHERE job_id=?',(job_id,)).fetchone())

    def activate(self,job_id:str,commit_rev:str)->dict:
        if not commit_rev:
            raise ValueError('missing_commit_receipt')
        with self.transaction() as db:
            row=db.execute('SELECT * FROM jobs WHERE job_id=?',(job_id,)).fetchone()
            if row is None:
                raise ValueError('unknown_job')
            data=json.loads(row['data'])
            if row['state']=='awaiting_commit':
                data['commit_rev']=commit_rev
                db.execute("UPDATE jobs SET data=?,state='ready' WHERE job_id=?",(canonical_json(data),job_id))
                # A verified new generation supersedes pending work for the same
                # evidence. Running leases finish their own freshness checks.
                sql = (f"SELECT job_id,data FROM jobs WHERE {EVIDENCE_PATH_SQL} IS ? AND job_id!=? "
                       "AND state IN ('ready','retry','deferred','pending_review','suspended')")
                params = [data.get('path'), job_id]
                if data.get('path', '').startswith('reviews/'):
                    sql += f" AND {REVIEW_ID_SQL} IS ?"
                    params.append(data.get('review_id'))
                for previous in db.execute(sql, params).fetchall():
                    old=json.loads(previous['data'])
                    old['reason']='superseded_input'
                    db.execute("UPDATE jobs SET data=?,state='invalidated',lease_token='',lease_until=0 WHERE job_id=?",(canonical_json(old),previous['job_id']))
                    db.execute('UPDATE proposals SET active=0 WHERE job_id=?',(previous['job_id'],))
            return self._job(db.execute('SELECT * FROM jobs WHERE job_id=?',(job_id,)).fetchone())

    def jobs(self, states=None, *, path=None) -> list[dict]:
        clauses, params = [], []
        if states is not None:
            states = (states,) if isinstance(states, str) else tuple(states)
            if not states:
                return []
            clauses.append('state IN (' + ','.join('?' for _ in states) + ')')
            params.extend(states)
        if path is not None:
            clauses.append(f'{EVIDENCE_PATH_SQL} IS ?')
            params.append(path)
        where = ' WHERE ' + ' AND '.join(clauses) if clauses else ''
        with self.connection() as db:
            rows = db.execute('SELECT * FROM jobs' + where + ' ORDER BY created,job_id', params)
            return [self._job(row) for row in rows]

    def lease(self,*,now:datetime,worker_id:str,limit:int=4,lease_seconds:int=120,lane:str|None=None)->list[dict]:
        if not 1<=limit<=4 or not 1<=lease_seconds<=120:
            raise ValueError('invalid_lease_limit')
        instant=timestamp(now)
        with self.transaction() as db:
            db.execute("UPDATE jobs SET state='ready',lease_token='',lease_until=0 WHERE state='running' AND lease_until<=?",(instant,))
            active=db.execute("SELECT COUNT(*) FROM jobs WHERE state='running' AND lease_until>?",(instant,)).fetchone()[0]
            limit=min(limit,max(0,4-active))
            if not limit:return []
            # Scan only the compact runnable queue in FIFO order, reading
            # payloads for the winning IDs after the optional lane filter.
            sql=f"SELECT job_id FROM jobs INDEXED BY triage_job_lease_order_v1 WHERE {_LEASE_STATES} AND not_before<=?"
            params=[instant]
            if lane:
                sql+=' AND lane=?';params.append(lane)
            sql+=' ORDER BY created,job_id LIMIT ?'; params.append(limit)
            rows=db.execute(sql,params).fetchall(); result=[]
            for selected in rows:
                row = db.execute('SELECT * FROM jobs WHERE job_id=?', (selected['job_id'],)).fetchone()
                token=worker_id+':'+uuid.uuid4().hex
                data=json.loads(row['data']);data['attempt_count']+=1
                db.execute("UPDATE jobs SET state='running',data=?,lease_token=?,lease_until=? WHERE job_id=?",(canonical_json(data),token,instant+lease_seconds,row['job_id']))
                result.append(self._job(db.execute('SELECT * FROM jobs WHERE job_id=?',(row['job_id'],)).fetchone()))
            return result

    def _leased(self,db,job_id,token,now=None):
        row=db.execute('SELECT * FROM jobs WHERE job_id=?',(job_id,)).fetchone()
        if row is None or row['state']!='running' or row['lease_token']!=token or row['lease_until']<=timestamp(now or utcnow()):
            raise ValueError('stale_lease')
        return row

    @contextmanager
    def fenced_lease(self,job_id,token):
        # Acquired after the canonical lock. Reassignment cannot cross a commit.
        with self.transaction() as db:
            self._leased(db,job_id,token)
            yield
            db.execute('UPDATE jobs SET lease_until=? WHERE job_id=? AND lease_token=?',(timestamp(utcnow())+120,job_id,token))

    def renew(self,job_id:str,lease_token:str,now:datetime)->None:
        with self.transaction() as db:
            self._leased(db,job_id,lease_token,now)
            db.execute('UPDATE jobs SET lease_until=? WHERE job_id=?',(timestamp(now)+120,job_id))

    def save_progress(self,job_id:str,lease_token:str,passage_results:dict)->None:
        with self.transaction() as db:
            row=self._leased(db,job_id,lease_token);data=json.loads(row['data']);data['passage_results']=passage_results
            db.execute('UPDATE jobs SET data=? WHERE job_id=?',(canonical_json(data),job_id))

    def finish(self,job_id:str,lease_token:str,*,state:str,decision:dict|None=None,reason:str='',not_before:datetime|None=None)->dict:
        if state not in STATES-{'awaiting_commit','running'}:
            raise ValueError('invalid_job_state')
        with self.transaction() as db:
            row=self._leased(db,job_id,lease_token);data=json.loads(row['data']);data['reason']=reason
            if decision is not None:
                data['decision']=decision
            lane='retry' if state=='retry' else row['lane']
            db.execute('UPDATE jobs SET data=?,state=?,lane=?,not_before=?,lease_token=?,lease_until=0 WHERE job_id=?',(canonical_json(data),state,lane,timestamp(not_before) if not_before else 0,'',job_id))
            return self._job(db.execute('SELECT * FROM jobs WHERE job_id=?',(job_id,)).fetchone())

    def put_proposals(self,job_id:str,lease_token:str,proposals:list[dict])->list[str]:
        with self.transaction() as db:
            self._leased(db,job_id,lease_token)
            ids=[]
            for proposal in proposals:
                pid=proposal['proposal_id']
                db.execute('INSERT OR IGNORE INTO proposals(proposal_id,job_id,data) VALUES(?,?,?)',(pid,job_id,canonical_json(proposal)));ids.append(pid)
            return ids

    def get_proposals(self,ids:list[str])->list[dict]:
        with self.connection() as db:
            result=[]
            for pid in ids:
                row=db.execute('SELECT data,active FROM proposals WHERE proposal_id=?',(pid,)).fetchone()
                if row:
                    result.append({**json.loads(row['data']),'active':bool(row['active'])})
            return result

    def all_proposals(self,*,active_only=False)->list[dict]:
        with self.connection() as db:
            sql='SELECT * FROM proposals'+(' WHERE active=1' if active_only else '')+' ORDER BY proposal_id'
            return [{**json.loads(r['data']),'active':bool(r['active'])} for r in db.execute(sql)]

    def reserve(self,request_id:str,estimated_tokens:int,now:datetime)->bool:
        if isinstance(estimated_tokens,bool) or not isinstance(estimated_tokens,int) or estimated_tokens<0:
            raise ValueError('invalid_token_reservation')
        instant=timestamp(now)
        with self.transaction() as db:
            if db.execute('SELECT 1 FROM requests WHERE request_id=?',(request_id,)).fetchone():
                return False
            used=db.execute('SELECT COALESCE(SUM(tokens),0) FROM requests WHERE created>?',(instant-86400,)).fetchone()[0]
            cap=db.execute("SELECT value FROM state WHERE key='local_token_budget'").fetchone()
            limit=json.loads(cap[0]) if cap else 1_000_000
            if limit and used+estimated_tokens>limit:
                return False
            db.execute('INSERT INTO requests(request_id,created,tokens) VALUES(?,?,?)',(request_id,instant,estimated_tokens))
            return True

    def configure_budget(self,limit:int,now:datetime)->int:
        """Share a local quota; zero disables the cap while retaining usage accounting."""
        if isinstance(limit,bool) or not isinstance(limit,int) or not 0<=limit<=100_000_000:
            raise ValueError('invalid_token_budget')
        with self.transaction() as db:
            row=db.execute("SELECT value FROM state WHERE key='local_token_budget'").fetchone()
            old=json.loads(row[0]) if row else 1_000_000
            db.execute("INSERT INTO state(key,value) VALUES('local_token_budget',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(canonical_json(limit),))
            changed=0
            used=db.execute('SELECT COALESCE(SUM(tokens),0) FROM requests WHERE created>?',(timestamp(now)-86400,)).fetchone()[0]
            if limit==0 or (old!=0 and limit>old) or used<limit*.9:
                predicate = f"state='deferred' AND {_JOB_REASON}='budget'"
                if limit==0 or (old!=0 and limit>old):
                    changed = db.execute("UPDATE jobs SET state='ready',not_before=0 WHERE " + predicate).rowcount
                else:
                    # Settled estimates can free quota early. Recheck in five minutes.
                    retry_at = timestamp(now) + 300
                    changed = db.execute("UPDATE jobs SET not_before=? WHERE " + predicate +
                                         " AND not_before>?", (retry_at, retry_at)).rowcount
            return changed

    def settle(self,request_id:str,input_tokens:int|None)->None:
        if input_tokens is not None and (isinstance(input_tokens,bool) or not isinstance(input_tokens,int) or input_tokens<0):
            raise ValueError('invalid_token_usage')
        with self.transaction() as db:
            if input_tokens is not None:
                db.execute('UPDATE requests SET tokens=?,settled=1 WHERE request_id=?',(input_tokens,request_id))
            else:
                db.execute('UPDATE requests SET settled=1 WHERE request_id=?',(request_id,))

    def claim_notice_pair(self,pair_key,notice_id,attempt_id):
        """Atomically reserve dispatch across notices/drainers; unknown delivery stays claimed."""
        key='owner_pair_delivery:'+pair_key
        with self.transaction() as db:
            row=db.execute('SELECT value FROM state WHERE key=?',(key,)).fetchone()
            if row and json.loads(row[0]) is not None:return False
            value=canonical_json({'notice_id':notice_id,'attempt_id':attempt_id,'state':'sending'})
            db.execute('INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,value))
            return True

    def finish_notice_pair(self,pair_key,notice_id,attempt_id,state):
        key='owner_pair_delivery:'+pair_key
        with self.transaction() as db:
            row=db.execute('SELECT value FROM state WHERE key=?',(key,)).fetchone()
            value=json.loads(row[0]) if row else None
            if not value or (value.get('notice_id'),value.get('attempt_id'))!=(notice_id,attempt_id):return
            value={**value,'state':state} if state in {'delivered','delivery_unknown'} else None
            db.execute('UPDATE state SET value=? WHERE key=?',(canonical_json(value),key))

    def get_state(self,key:str,default=None):
        with self.connection() as db:
            row=db.execute('SELECT value FROM state WHERE key=?',(key,)).fetchone()
            return json.loads(row[0]) if row else default

    def get_states(self, keys):
        with self.connection() as db:
            rows = db.execute(
                'SELECT key,value FROM state WHERE key IN (SELECT value FROM json_each(?))',
                (json.dumps(keys),),
            )
            return {row['key']: json.loads(row['value']) for row in rows}

    def set_state(self,key:str,value)->None:
        with self.transaction() as db:
            db.execute('INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,canonical_json(value)))

    def status(self,job_id:str='')->dict:
        with self.connection() as db:
            rows=db.execute('SELECT state,COUNT(*) n,MIN(created) oldest FROM jobs GROUP BY state').fetchall()
            pending=[r for r in rows if r['state'] in {'awaiting_commit','ready','running','retry','deferred','suspended'}]
            oldest=min((r['oldest'] for r in pending),default=utcnow().timestamp())
            job=self._job(db.execute('SELECT * FROM jobs WHERE job_id=?',(job_id,)).fetchone()) if job_id else None
            cap=db.execute("SELECT value FROM state WHERE key='local_token_budget'").fetchone()
            used=db.execute('SELECT COALESCE(SUM(tokens),0) FROM requests WHERE created>?',(utcnow().timestamp()-86400,)).fetchone()[0]
            local_budget={'used_24h':used,'limit_24h':json.loads(cap[0]) if cap else 1_000_000,'scope':'local_rolling_24h','provider_balance_checked':False}
            failures={}
            reason_counts = db.execute(
                f"SELECT {_JOB_REASON} AS reason,COUNT(*) n FROM jobs "
                "WHERE state IN ('retry','deferred','suspended','pending_review') GROUP BY state,reason")
            for row in reason_counts:
                reason = row['reason']
                if isinstance(reason, str) and (reason.startswith('provider_') or reason in
                        {'auth','not_configured','local_processing_failed','rate_limit','transient'}):
                    failures[reason] = failures.get(reason, 0) + row['n']
            return {'local_token_budget':local_budget,'queue_depth':sum(r['n'] for r in pending),'oldest_job_age_seconds':max(0,int(utcnow().timestamp()-oldest)),
                'pending_verification':sum(r['n'] for r in rows if r['state']=='pending_review'),'job':job,'operational_failures':failures}

    def snapshot(self,destination:Path)->None:
        destination=Path(destination)
        with self.connection() as source:
            target=sqlite3.connect(destination)
            try:
                source.backup(target)
            finally:
                target.close()
        os.chmod(destination,0o600)

    def begin_review(self,now:datetime,force:bool=False)->dict:
        instant=timestamp(now)
        with self.transaction() as db:
            row=db.execute("SELECT value FROM state WHERE key='review_cycle'").fetchone()
            cycle=json.loads(row[0]) if row else {}
            if cycle.get('lease_until',0)>instant:return {'state':'busy'}
            due=db.execute("SELECT value FROM state WHERE key='next_due_utc'").fetchone()
            if not cycle and due and not force and datetime.fromisoformat(json.loads(due[0]))>now:return {'state':'not_due'}
            cycle.update({'review_token':uuid.uuid4().hex,'lease_until':instant+900,'cursor':cycle.get('cursor',''),'counts':cycle.get('counts',{}),'started_at':cycle.get('started_at',now.isoformat())})
            db.execute("INSERT INTO state(key,value) VALUES('review_cycle',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(canonical_json(cycle),))
            return {'state':'started',**cycle}

    def checkpoint_review(self,review_token:str,cursor:str,counts:dict)->None:
        with self.transaction() as db:
            row=db.execute("SELECT value FROM state WHERE key='review_cycle'").fetchone()
            cycle=json.loads(row[0]) if row else {}
            if cycle.get('review_token')!=review_token:raise ValueError('stale_review_lease')
            cycle.update(cursor=cursor,counts=counts,lease_until=0)
            db.execute("UPDATE state SET value=? WHERE key='review_cycle'",(canonical_json(cycle),))

    def complete_review(self,review_token:str,completed_at:datetime)->None:
        with self.transaction() as db:
            row=db.execute("SELECT value FROM state WHERE key='review_cycle'").fetchone()
            cycle=json.loads(row[0]) if row else {}
            if cycle.get('review_token')!=review_token:raise ValueError('stale_review_lease')
            report={**cycle.get('counts',{}),'started_at':cycle['started_at'],'completed_at':completed_at.isoformat(),'complete':True}
            for key,value in (('last_review',report),('next_due_utc',(completed_at+timedelta(hours=72)).isoformat())):
                db.execute('INSERT INTO state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,canonical_json(value)))
            db.execute("DELETE FROM state WHERE key='review_cycle'")

    def next_budget_time(self,now):
        with self.connection() as db:
            value=db.execute('SELECT MIN(created) FROM requests WHERE created>?',(timestamp(now)-86400,)).fetchone()[0]
            return datetime.fromtimestamp(value+86400.001,timezone.utc) if value is not None else now+timedelta(seconds=5)

    def enqueue_notice(self,review_id:str,proposal_id:str)->dict:
        import re
        if not re.fullmatch('[0-9a-f]{16}',review_id) or not re.fullmatch('[0-9a-f]{64}',proposal_id):raise ValueError('invalid_notice_binding')
        with self.transaction() as db:
            proposals=[json.loads(r[0]) for r in db.execute('SELECT data FROM proposals WHERE active=1')]
            selected=sorted(p['proposal_id'] for p in proposals if p.get('review_id')==review_id)
            if proposal_id not in selected:raise ValueError('inactive_notice_proposal')
            notice_id=sha256((review_id+'\0'+canonical_json(selected)).encode())
            data={'proposal_ids':selected,'attempt_count':0}
            db.execute("INSERT OR IGNORE INTO outbox(notice_id,review_id,proposal_id,state,data) VALUES(?,?,?,'ready',?)",(notice_id,review_id,selected[0],canonical_json(data)))
            row=db.execute('SELECT * FROM outbox WHERE notice_id=?',(notice_id,)).fetchone()
            return {**dict(row),'data':json.loads(row['data'])}

    def begin_delivery(self,notice_id:str,now:datetime)->dict:
        with self.transaction() as db:
            row=db.execute('SELECT * FROM outbox WHERE notice_id=?',(notice_id,)).fetchone()
            if not row or row['state'] not in {'ready','failed'} or row['not_before']>timestamp(now):raise ValueError('notice_not_ready')
            data=json.loads(row['data']);data['attempt_count']+=1
            if data['attempt_count']>3:raise ValueError('delivery_attempts_exhausted')
            aid=uuid.uuid4().hex;data['attempt_id']=aid
            attempt={'created_at':timestamp(now),'message_id':None,'reason':''}
            db.execute("INSERT INTO attempts(attempt_id,notice_id,state,data) VALUES(?,?,'sending',?)",(aid,notice_id,canonical_json(attempt)))
            db.execute("UPDATE outbox SET state='sending',data=? WHERE notice_id=?",(canonical_json(data),notice_id))
            return {'attempt_id':aid,'notice_id':notice_id,'review_id':row['review_id'],'proposal_id':row['proposal_id'],'proposal_ids':data['proposal_ids']}

    def finish_delivery(self,attempt_id:str,result:dict)->None:
        state=result['state']
        if state not in {'delivered','failed','delivery_unknown','cancelled'}:raise ValueError('invalid_delivery_state')
        with self.transaction() as db:
            attempt=db.execute('SELECT * FROM attempts WHERE attempt_id=?',(attempt_id,)).fetchone()
            if not attempt:raise ValueError('unknown_delivery_attempt')
            row=db.execute('SELECT * FROM outbox WHERE notice_id=?',(attempt['notice_id'],)).fetchone()
            data=json.loads(row['data'])
            if data.get('attempt_id')!=attempt_id:raise ValueError('stale_delivery_attempt')
            receipt={**json.loads(attempt['data']),**result}
            db.execute('UPDATE attempts SET state=?,data=? WHERE attempt_id=?',(state,canonical_json(receipt),attempt_id))
            not_before=receipt['created_at']+300 if state=='failed' else 0
            db.execute('UPDATE outbox SET state=?,not_before=? WHERE notice_id=?',(state,not_before,attempt['notice_id']))

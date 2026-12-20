import os,tempfile,unittest
from pathlib import Path
from datetime import datetime,timezone
from unittest.mock import patch
from second_brain_mcp.triage_store import TriageStore
from second_brain_mcp.triage_config import TriageConfig

class UnlimitedBudgetTests(unittest.TestCase):
    def test_zero_environment_budget_is_unlimited_but_invalid_text_is_rejected(self):
        for value,enabled in [('0',True),('oops',False),('-1',False)]:
            with patch.dict(os.environ,{'SECOND_BRAIN_TRIAGE_ENABLED':'1','SECOND_BRAIN_TRIAGE_TOKEN_BUDGET':value},clear=True):
                c=TriageConfig.from_environment();self.assertEqual(c.enabled,enabled)
                if enabled:self.assertEqual(c.token_budget,0)
    def test_unlimited_keeps_accounting_and_releases_only_budget_deferrals(self):
        with tempfile.TemporaryDirectory() as path:
            store=TriageStore(Path(path));now=datetime.now(timezone.utc)
            store.configure_budget(10,now)
            self.assertFalse(store.reserve('large',100,now))
            with store.transaction() as db:
                for jid,reason in [('a','budget'),('b','provider_invalid_response')]:
                    db.execute("insert into jobs(job_id,data,state,lane,created,not_before) values(?,?,'deferred','retry',?,?)",(jid,'{"reason":"'+reason+'"}',now.timestamp(),now.timestamp()+3600))
            self.assertEqual(store.configure_budget(0,now),1)
            self.assertTrue(store.reserve('large',100_000_001,now))
            self.assertFalse(store.reserve('large',1,now))
            store.settle('large',125)
            self.assertEqual(store.status()['local_token_budget']['used_24h'],125)
            self.assertEqual(store.status()['local_token_budget']['limit_24h'],0)
            with store.connection() as db:
                self.assertEqual(db.execute('select job_id,state from jobs order by job_id').fetchall()[0]['state'],'ready')
                self.assertEqual(db.execute("select state from jobs where job_id='b'").fetchone()[0],'deferred')
            store.configure_budget(10,now)
            self.assertFalse(store.reserve('limited-again',1,now))

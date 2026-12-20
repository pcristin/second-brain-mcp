import io
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from scripts import drain_embedding_queue as worker


class EmbeddingWorkerExitTests(unittest.TestCase):
    def test_successful_continuation_is_not_a_service_failure(self):
        result={'jobs':[{'status':'queued','error':'','result':{'updated':25,'remaining':200,'failed':0}}]}
        with patch.object(worker,'load_env_file'),patch.object(worker,'drain_queue',return_value=result),redirect_stdout(io.StringIO()):
            self.assertEqual(worker.main([]),0)

    def test_actual_failure_still_fails_the_service(self):
        result={'jobs':[{'status':'failed','error':'provider error'}]}
        with patch.object(worker,'load_env_file'),patch.object(worker,'drain_queue',return_value=result),redirect_stdout(io.StringIO()):
            self.assertEqual(worker.main([]),1)

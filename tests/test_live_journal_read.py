"""Readers waiting on a live canonical writer need no exclusive recovery pass."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from threading import Event, local
import unittest
from unittest.mock import patch

from second_brain_mcp import memory_operations
from second_brain_mcp.memory_operation_journal import PENDING_REL
from second_brain_mcp.vault_updates import wiki_source_lock


class LiveJournalReadTests(unittest.TestCase):
    def test_finished_writer_admits_waiting_readers_together(self):
        with tempfile.TemporaryDirectory() as tmp, ThreadPoolExecutor(2) as pool:
            root = Path(tmp)
            journal = root / PENDING_REL / 'live.json'
            journal.parent.mkdir(parents=True)
            admitted = [Event(), Event()]
            original = memory_operations.pending_records

            def reader(event):
                event_holder.event = event
                return memory_operations.recover_operations(root)

            event_holder = local()
            def observed(root):
                records = original(root)
                if records:
                    event_holder.event.set()
                return records

            with patch.object(memory_operations, 'pending_records', observed), patch.object(
                    memory_operations, '_recover_locked', wraps=memory_operations._recover_locked) as recover:
                with wiki_source_lock(root, exclusive=True):
                    journal.write_text('{}')
                    reads = [pool.submit(reader, event) for event in admitted]
                    self.assertTrue(all(event.wait(5) for event in admitted))
                    journal.unlink()
                self.assertEqual([f.result(timeout=5) for f in reads], [[], []])
                recover.assert_not_called()

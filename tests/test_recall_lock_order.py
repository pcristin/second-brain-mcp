"""Deterministic interleavings for request memo and mutation-lock ordering."""
import sqlite3
import threading
import unittest

from second_brain_mcp.vault_refresh import RecallRefreshMemo, bind_recall_refresh
from tests.recall_concurrency_support import RecallGenerationFixture


class BoundedProbeLock:
    """Real reentrant lock with a watchdog so a regression cannot hang tests."""
    def __init__(self, name, *, before_enter=None, after_enter=None):
        self.lock = threading.RLock()
        self.name = name
        self.before_enter = before_enter
        self.after_enter = after_enter

    def __enter__(self):
        if self.before_enter:
            self.before_enter()
        if not self.lock.acquire(timeout=3):
            raise TimeoutError(f"lock inversion: {self.name}")
        try:
            if self.after_enter:
                self.after_enter()
        except BaseException:
            self.lock.release()
            raise
        return self

    def __exit__(self, *args):
        self.lock.release()


class RecallLockOrderTests(RecallGenerationFixture, unittest.TestCase):
    def check_interleaving(self, *, rebuild):
        temporary, root, vault = self.make_vault()
        self.addCleanup(temporary.cleanup)
        refresh_holds_memo = threading.Event()
        checker_waits_for_memo = threading.Event()
        paused = False

        def before_memo():
            if threading.current_thread().name == "checking":
                checker_waits_for_memo.set()

        def after_memo():
            nonlocal paused
            if threading.current_thread().name == "refreshing" and not paused:
                paused = True
                refresh_holds_memo.set()
                if not checker_waits_for_memo.wait(timeout=3):
                    raise TimeoutError("checker never reached memo")

        memo = RecallRefreshMemo(root.as_posix())
        memo.lock = BoundedProbeLock("memo", before_enter=before_memo, after_enter=after_memo)
        object.__setattr__(vault, "_mutation_thread_lock", BoundedProbeLock("mutation"))
        results, errors = {}, []

        def run(name):
            try:
                with bind_recall_refresh(memo):
                    if name == "refreshing":
                        results[name] = vault._ensure_fresh_retrieval_index()
                    elif rebuild:
                        results[name] = vault.rebuild_retrieval_index()
                    else:
                        with sqlite3.connect(vault._retrieval_db_path()) as conn:
                            results[name] = vault._retrieval_index_is_fresh(conn)
            except BaseException as exc:
                errors.append(repr(exc))

        refresh = threading.Thread(target=run, args=("refreshing",), name="refreshing", daemon=True)
        checker = threading.Thread(target=run, args=("checking",), name="checking", daemon=True)
        refresh.start()
        self.assertTrue(refresh_holds_memo.wait(timeout=3))
        checker.start()
        for thread in (refresh, checker):
            thread.join(timeout=8)
        self.assertFalse(refresh.is_alive() or checker.is_alive(), "workers did not exit")
        self.assertEqual(errors, [], "competing readers acquired memo/mutation locks in reverse order")
        self.assertTrue(results["refreshing"])
        self.assertTrue(results["checking"])
        self.assertTrue(vault._ensure_fresh_retrieval_index())

    def test_freshness_check_and_refresh_share_memo_without_lock_inversion(self):
        self.check_interleaving(rebuild=False)

    def test_direct_rebuild_and_refresh_share_memo_without_lock_inversion(self):
        self.check_interleaving(rebuild=True)

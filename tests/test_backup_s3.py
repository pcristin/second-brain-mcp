import hashlib
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import tempfile
import unittest


class Missing(Exception):
    response = {'Error': {'Code': 'NoSuchKey'}}


class FakeS3:
    def __init__(self):
        self.objects = {}
        self.events = []
        self.fail_put = None
        self.corrupt_get = None
        self.fail_delete = False
        self.versioning = {}

    def get_bucket_versioning(self, **kwargs):
        return self.versioning

    def get_object(self, Bucket, Key):
        self.events.append(('get', Key))
        if Key not in self.objects:
            raise Missing()
        data = self.objects[Key]
        if self.corrupt_get and self.corrupt_get in Key:
            data = b'!' + data[1:]
        return {'Body': io.BytesIO(data), 'ContentLength': len(data),
                'ETag': '"' + hashlib.md5(data, usedforsecurity=False).hexdigest() + '"'}

    def put_object(self, Bucket, Key, Body, **kwargs):
        self.events.append(('put', Key))
        if self.fail_put and self.fail_put in Key:
            raise RuntimeError('secret must never escape')
        if kwargs.get('IfNoneMatch') == '*' and Key in self.objects:
            raise AssertionError('immutable generation overwritten')
        if 'IfMatch' in kwargs:
            # S3-compatible GET quotes its ETag, but conditional PUT requires the bare value.
            assert kwargs['IfMatch'] == hashlib.md5(self.objects[Key], usedforsecurity=False).hexdigest()
        assert kwargs['ACL'] == 'private'
        self.objects[Key] = Body.read() if hasattr(Body, 'read') else Body

    def delete_object(self, Bucket, Key):
        self.events.append(('delete', Key))
        if self.fail_delete:
            raise RuntimeError('delete unavailable')
        self.objects.pop(Key, None)


class S3DeliveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / 'source'
        self.source.mkdir()
        self.state = self.root / 'state'
        self.state.mkdir(mode=0o700)
        self.client = FakeS3()
        self.write_backup('1234abcd')

    def write_backup(self, suffix):
        self.archive = f'second-brain-private-20261018T010203Z-{suffix}.tar.gz.gpg'
        self.data = b'ciphertext' + suffix.encode()
        (self.source / self.archive).write_bytes(self.data)
        self.receipt = dict(archive=self.archive, sha256=hashlib.sha256(self.data).hexdigest(),
                            verified=True, encrypted=True, files=2, raw_files=1,
                            triage_state=True, created_at=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat())
        (self.source / 'latest-verified.json').write_text(json.dumps(self.receipt))

    def deliver(self):
        from second_brain_mcp.backup_s3 import upload_private_backup
        return upload_private_backup(self.source, self.state, self.client,
                                     bucket='example-backup-bucket', prefix='second-brain')

    def test_storage_quoted_etag_rotation_verifies_before_pruning_and_keeps_unrelated(self):
        first = self.deliver()
        old_keys = set(self.client.objects) - {'second-brain/latest.json'}
        self.client.objects['unrelated/keep'] = b'untouched'
        self.write_backup('8765abcd')
        self.client.events.clear()
        result = self.deliver()
        self.assertEqual(result['status'], 'remote_verified')
        self.assertEqual(result['bytes'], len(self.data))
        self.assertEqual(result['sha256'], self.receipt['sha256'])
        self.assertFalse(old_keys & set(self.client.objects))
        self.assertEqual(self.client.objects['unrelated/keep'], b'untouched')
        pointer_read = self.client.events.index(('get', 'second-brain/latest.json'),
                                                self.client.events.index(('put', 'second-brain/latest.json')))
        self.assertGreater(next(i for i, event in enumerate(self.client.events)
                                if event[0] == 'delete'), pointer_read)
        self.assertEqual(first['status'], 'remote_verified')

    def test_rerun_does_not_replace_existing_immutable_generation(self):
        self.deliver()
        self.client.events.clear()
        self.assertEqual(self.deliver()['status'], 'remote_verified')
        self.assertFalse(any(event[0] == 'put' for event in self.client.events))

    def test_corrupted_archive_or_receipt_never_updates_pointer_or_deletes(self):
        for target in ('archive.gpg', 'receipt.json'):
            with self.subTest(target=target):
                self.client = FakeS3()
                self.write_backup('1234abcd')
                self.deliver()
                previous = self.client.objects['second-brain/latest.json']
                self.write_backup('8765abcd')
                self.client.corrupt_get = target
                self.client.events.clear()
                with self.assertRaises(ValueError):
                    self.deliver()
                self.assertEqual(self.client.objects['second-brain/latest.json'], previous)
                self.assertFalse(any(e[0] == 'delete' for e in self.client.events))

    def test_upload_failure_preserves_previous_and_retry_finishes_partial_generation(self):
        self.deliver()
        previous = self.client.objects['second-brain/latest.json']
        self.write_backup('8765abcd')
        self.client.fail_put = 'receipt.json'
        with self.assertRaises(RuntimeError):
            self.deliver()
        self.assertEqual(self.client.objects['second-brain/latest.json'], previous)
        self.client.fail_put = None
        self.assertEqual(self.deliver()['status'], 'remote_verified')
        self.assertEqual(len(self.client.objects), 3)

    def test_cleanup_failure_is_reported_and_retried_without_losing_new_backup(self):
        self.deliver()
        self.write_backup('8765abcd')
        self.client.fail_delete = True
        result = self.deliver()
        self.assertEqual(result['status'], 'remote_verified_cleanup_pending')
        self.assertEqual(len(self.client.objects), 5)
        self.client.fail_delete = False
        self.assertEqual(self.deliver()['status'], 'remote_verified')
        self.assertEqual(len(self.client.objects), 3)

    def test_versioned_or_suspended_bucket_is_rejected_before_upload(self):
        for status in ('Enabled', 'Suspended'):
            self.client.versioning = {'Status': status}
            with self.subTest(status=status), self.assertRaises(ValueError):
                self.deliver()
            self.assertEqual(self.client.objects, {})

    def test_untrusted_pointer_cannot_direct_deletes_outside_managed_generation(self):
        self.deliver()
        pointer = json.loads(self.client.objects['second-brain/latest.json'])
        pointer['previous_archive'] = '../unrelated'
        self.client.objects['second-brain/latest.json'] = json.dumps(pointer).encode()
        self.client.events.clear()
        with self.assertRaises(ValueError):
            self.deliver()
        self.assertFalse(any(e[0] in ('put', 'delete') for e in self.client.events))

    def test_partial_generation_is_cleaned_after_source_rotates_and_new_publish_verifies(self):
        self.deliver()
        self.write_backup('8765abcd')
        self.client.fail_put = 'receipt.json'
        with self.assertRaises(RuntimeError):
            self.deliver()
        partial = set(self.client.objects) - {'second-brain/latest.json'}
        self.write_backup('abcdef12')
        self.client.fail_put = None
        self.client.events.clear()
        self.assertEqual(self.deliver()['status'], 'remote_verified')
        self.assertEqual(len(self.client.objects), 3)
        self.assertFalse(partial & set(self.client.objects))
        publish = self.client.events.index(('put', 'second-brain/latest.json'))
        self.assertGreater(next(i for i, e in enumerate(self.client.events) if e[0] == 'delete'), publish)

    def test_untrusted_local_journal_is_rejected_without_remote_mutations(self):
        journal = self.state / 'pending.json'
        journal.write_text(json.dumps(dict(version=1, bucket='example-backup-bucket',
                                          prefix='second-brain', archives=['../other'])))
        journal.chmod(0o600)
        with self.assertRaises(ValueError):
            self.deliver()
        self.assertEqual(self.client.objects, {})
        journal.unlink()
        other = self.root / 'other'
        other.write_text('{}')
        journal.symlink_to(other)
        with self.assertRaises((ValueError, OSError)):
            self.deliver()

    def test_stale_and_future_local_receipts_are_rejected_without_upload(self):
        for delta in (timedelta(hours=-37), timedelta(minutes=6)):
            self.receipt['created_at'] = (datetime.now(timezone.utc) + delta).isoformat()
            (self.source / 'latest-verified.json').write_text(json.dumps(self.receipt))
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                self.deliver()
            self.assertEqual(self.client.objects, {})

    def test_stale_local_backup_never_replaces_newer_remote(self):
        self.receipt['created_at'] = datetime.now(timezone.utc).isoformat()
        (self.source / 'latest-verified.json').write_text(json.dumps(self.receipt))
        self.deliver()
        self.write_backup('8765abcd')
        self.client.events.clear()
        with self.assertRaises(ValueError):
            self.deliver()
        self.assertFalse(any(e[0] in ('put', 'delete') for e in self.client.events))

    def test_pointer_publication_error_after_remote_success_is_safe_to_retry(self):
        self.deliver()
        self.write_backup('8765abcd')
        put = self.client.put_object
        def uncertain(**kwargs):
            put(**kwargs)
            if kwargs['Key'].endswith('latest.json'):
                raise RuntimeError('response lost')
        self.client.put_object = uncertain
        with self.assertRaises(RuntimeError):
            self.deliver()
        self.assertEqual(len(self.client.objects), 5)
        self.client.put_object = put
        self.assertEqual(self.deliver()['status'], 'remote_verified')
        self.assertEqual(len(self.client.objects), 3)

    def test_pointer_mismatch_after_publish_withholds_previous_cleanup(self):
        self.deliver()
        self.write_backup('8765abcd')
        put = self.client.put_object
        def corrupt_pointer(**kwargs):
            put(**kwargs)
            if kwargs['Key'].endswith('latest.json'):
                self.client.corrupt_get = 'latest.json'
        self.client.put_object = corrupt_pointer
        self.client.events.clear()
        with self.assertRaises(ValueError):
            self.deliver()
        self.assertFalse(any(e[0] == 'delete' for e in self.client.events))
        self.assertEqual(len(self.client.objects), 5)

    def test_malformed_pointer_is_bounded_and_cannot_trigger_writes(self):
        self.deliver()
        valid = self.client.objects['second-brain/latest.json']
        parsed = json.loads(valid)
        wrong_type = dict(parsed, bytes=True)
        cases = [b'[]', b'{}', b'x' * 65537,
                 valid[:-1] + b', "version": 1}',
                 json.dumps(dict(parsed, unexpected='value')).encode(),
                 json.dumps(wrong_type).encode(),
                 json.dumps(dict(parsed, previous_archive=parsed['archive'])).encode()]
        for raw in cases:
            self.client.objects['second-brain/latest.json'] = raw
            self.client.events.clear()
            with self.subTest(size=len(raw)), self.assertRaises(ValueError):
                self.deliver()
            self.assertFalse(any(e[0] in ('put', 'delete') for e in self.client.events))

    def test_concurrent_pointer_change_rejects_publish_and_preserves_all_generations(self):
        self.deliver()
        previous = self.client.objects['second-brain/latest.json']
        self.write_backup('8765abcd')
        put = self.client.put_object
        def competing_write(**kwargs):
            if kwargs['Key'].endswith('latest.json'):
                self.client.objects[kwargs['Key']] = previous + b' '
            put(**kwargs)
        self.client.put_object = competing_write
        self.client.events.clear()
        with self.assertRaises(AssertionError):
            self.deliver()
        self.assertEqual(self.client.objects['second-brain/latest.json'], previous + b' ')
        self.assertFalse(any(e[0] == 'delete' for e in self.client.events))
        self.assertEqual(len(self.client.objects), 5)

    def test_invalid_storage_etag_cannot_weaken_conditional_publication(self):
        self.deliver()
        self.write_backup('8765abcd')
        get = self.client.get_object
        malformed = ('*', '"*"', '', '""', '"' + 'a' * 32, 'a' * 32 + '"',
                     'W/"' + 'a' * 32 + '"', 'a' * 32 + ',' + 'b' * 32,
                     '"' + 'a' * 32 + '"\n', 'a' * 64, None, 123)
        for etag in malformed:
            def malformed_etag(**kwargs):
                result = get(**kwargs)
                if kwargs['Key'].endswith('latest.json'):
                    result['ETag'] = etag
                return result
            self.client.get_object = malformed_etag
            self.client.events.clear()
            with self.subTest(etag=etag), self.assertRaises(ValueError):
                self.deliver()
            self.assertFalse(any(e[0] in ('put', 'delete') for e in self.client.events))

    def test_state_directory_is_private_and_lock_blocks_concurrent_run(self):
        import fcntl
        lock = self.state / 'upload.lock'
        lock.touch(mode=0o600)
        with lock.open('rb') as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(ValueError):
                self.deliver()
        self.state.chmod(0o755)
        with self.assertRaises(ValueError):
            self.deliver()
        self.assertEqual(self.client.objects, {})


if __name__ == '__main__':
    unittest.main()

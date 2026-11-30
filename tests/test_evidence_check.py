"""Exercise the operator's search -> citation -> recheck workflow."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from runtime import Archive


class EvidenceCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / 'archive.sqlite'
        self.manifest = Path(self.tmp.name) / 'quote.json'
        self.add('house-a', 'Договор 🏠 действует до июня')
        self.add('house-b', 'Договор 🏠 действует до июня')
        with ArchiveForTest(self.db) as archive:
            hits = archive.search('owner', 'договор')['hits']
        self.hit = next(hit for hit in hits if hit['conversation'] == 'house-a')
        self.claim = {k: self.hit[k] for k in ('source', 'account', 'conversation', 'record_id', 'revision', 'content_hash')}
        self.claim.update(start=8, end=26, quote=self.hit['text'][8:26])

    def add(self, conversation, text):
        p = Path(self.tmp.name) / 'import.json'
        p.write_text(json.dumps({'id': conversation, 'messages': [{'id': 1, 'type': 'message', 'text': text}]}), encoding='utf-8')
        with ArchiveForTest(self.db) as archive:
            archive.import_file(p, 'telegram', 'offline', conversation, 'owner')

    def check(self, *, db=None, owner='owner', **overrides):
        self.manifest.write_text(json.dumps({**self.claim, **overrides}), encoding='utf-8')
        return subprocess.run(
            [sys.executable, 'runtime.py', '--db', str(db or self.db), '--owner', owner,
             'verify-evidence', str(self.manifest)], text=True, capture_output=True)

    def test_exact_original_unicode_span(self):
        out = self.check()
        self.assertEqual(out.returncode, 0, out.stderr)
        report = json.loads(out.stdout)
        self.assertEqual(report['status'], 'matched_current_observation')
        self.assertEqual(report['revision'], self.hit['revision'])
        self.assertNotIn('quote', report)

    def test_identical_text_does_not_verify_in_wrong_conversation(self):
        out = self.check(conversation='house-b')
        self.assertEqual(out.returncode, 3)
        self.assertEqual(json.loads(out.stdout)['status'], 'record_outside_claim_scope')

    def test_old_observation_does_not_pass_as_current(self):
        self.add('house-a', 'Договор 🏠 действует до августа')
        out = self.check()
        self.assertEqual(out.returncode, 3)
        self.assertEqual(json.loads(out.stdout)['status'], 'revision_changed')

    def test_changed_hash_and_wrong_quote_are_rejected(self):
        for overrides in ({'content_hash': '0'*64}, {'quote': 'выдуманное содержание'}, {'start': 7}):
            with self.subTest(overrides=overrides):
                out = self.check(**overrides)
                self.assertEqual(out.returncode, 3, out.stderr)

    def test_one_command_pin_then_verify_without_manual_offsets(self):
        short = Path(self.tmp.name) / 'phrase.txt'
        short.write_text('действует до июня', encoding='utf-8')
        out = subprocess.run(
            [sys.executable, 'runtime.py', '--db', str(self.db), '--owner', 'owner',
             'pin-evidence', self.hit['record_id'], str(short)], text=True, capture_output=True)
        self.assertEqual(out.returncode, 0, out.stderr)
        pin = json.loads(out.stdout)
        self.assertEqual(pin['start'], 10)
        self.assertEqual(pin['conversation'], 'house-a')
        self.assertEqual(self.check(**pin).returncode, 0)

    def test_no_archive_creation_or_wrong_owner_read(self):
        missing = self.db.with_name('missing.sqlite')
        self.assertEqual(self.check(db=missing).returncode, 2)
        self.assertFalse(missing.exists())
        self.assertEqual(self.check(owner='someone-else').returncode, 2)


class ArchiveForTest:
    def __init__(self, path):
        self.archive = Archive(path, 'owner')
    def __enter__(self):
        return self.archive
    def __exit__(self, *args):
        self.archive.close()

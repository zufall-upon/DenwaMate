#!/usr/bin/env python3
"""Non-billing checks for distribution gates, Git input and archive layout."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

sys.dont_write_bytecode = True
import make_distribution as distribution


REVISION = 'a' * 40
FIXTURES = {
    'docs/distribution.md': b'# Synthetic documentation\n',
    'src/main.rs': b'fn main() {}\n',
    'tools/start_wsl_poc.sh': b'#!/bin/sh\nexit 0\n',
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def blob_id(data):
    return hashlib.sha1(b'blob ' + str(len(data)).encode() + b'\0' + data).hexdigest().encode()


class DistributionTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix='distribution-check-')
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_real_head_cli_and_legacy_entrypoint_block_before_creating_output(self):
        revision = subprocess.run(['git', '-C', str(distribution.ROOT), 'rev-parse', '--verify', 'HEAD^{commit}'],
                                  check=True, capture_output=True, text=True).stdout.strip()
        for target, command in (
            ('ubuntu', [sys.executable, str(distribution.ROOT / 'tools/make_distribution.py'), 'ubuntu']),
            ('windows', [sys.executable, str(distribution.ROOT / 'tools/make_distribution.py'), 'windows']),
            ('legacy', [sys.executable, str(distribution.ROOT / 'tools/make_windows_bundle.py')]),
        ):
            with self.subTest(entrypoint=target):
                output = self.root / ('output-' + target)
                result = subprocess.run([*command, str(output), '--revision', revision],
                                        capture_output=True, text=True,
                                        env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('complete source privacy review is required', result.stderr)
                self.assertFalse(output.exists())
        output = self.root / 'old-interface.zip'
        result = subprocess.run([sys.executable, str(distribution.ROOT / 'tools/make_windows_bundle.py'), str(output)],
                                capture_output=True, text=True,
                                env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}, timeout=10)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('complete source privacy review is required', result.stderr)
        self.assertFalse(output.exists())

    def git_response(self, *, bad_mode=False, wrong_head=False, changed_blob=False):
        ids = {name: blob_id(data) for name, data in FIXTURES.items()}

        def run(args, **kwargs):
            if 'rev-parse' in args:
                output = (('b' * 40 if wrong_head else REVISION) + '\n').encode()
            elif 'ls-tree' in args:
                self.assertEqual(args[-len(FIXTURES):], list(FIXTURES))
                output = b''.join((b'120000' if bad_mode else b'100644') + b' blob ' + ids[name]
                                  + b'\t' + name.encode() + b'\0' for name in FIXTURES)
            elif 'cat-file' in args:
                self.assertEqual(kwargs['input'], b''.join(ids[name] + b'\n' for name in FIXTURES))
                blobs = {**FIXTURES}
                if changed_blob:
                    blobs['src/main.rs'] = b'changed'
                output = b''.join(ids[name] + b' blob ' + str(len(blobs[name])).encode() + b'\n'
                                  + blobs[name] + b'\n' for name in FIXTURES)
            else:
                self.fail('unexpected subprocess')
            return subprocess.CompletedProcess(args, 0, stdout=output)
        return run

    def test_git_blob_inputs_are_exact_reviewed_regular_files(self):
        approved = {name: digest(data) for name, data in FIXTURES.items()}
        with patch.object(distribution.subprocess, 'run', side_effect=self.git_response()):
            actual = distribution.git_sources(self.root, REVISION, tuple(FIXTURES), approved)
        self.assertEqual(actual, FIXTURES)
        for failure, error in (({'bad_mode': True}, 'non-regular'),
                               ({'wrong_head': True}, 'checked-out commit'),
                               ({'changed_blob': True}, 'differs from privacy-reviewed')):
            with self.subTest(failure=failure), patch.object(
                    distribution.subprocess, 'run', side_effect=self.git_response(**failure)):
                with self.assertRaisesRegex(ValueError, error):
                    distribution.git_sources(self.root, REVISION, tuple(FIXTURES), approved)
        with self.assertRaisesRegex(ValueError, 'privacy review'):
            distribution.git_sources(self.root, REVISION, tuple(FIXTURES), {})

    def test_git_loader_reads_real_commit(self):
        root = distribution.ROOT
        revision = subprocess.run(['git', '-C', str(root), 'rev-parse', '--verify', 'HEAD^{commit}'],
                                  check=True, capture_output=True, text=True).stdout.strip()
        names = ('.gitignore', 'fixtures/speech/manifest.json')
        originals = {name: subprocess.run(['git', '-C', str(root), 'show', f'{revision}:{name}'],
                                          check=True, capture_output=True).stdout for name in names}
        approved = {name: digest(data) for name, data in originals.items()}
        self.assertEqual(distribution.git_sources(root, revision, names, approved), originals)

    def test_both_archives_share_content_and_commit(self):
        windows = self.root / 'windows.zip'
        ubuntu = self.root / 'ubuntu.tar.gz'
        distribution.write_bundle(windows, 'windows', REVISION, FIXTURES)
        distribution.write_bundle(ubuntu, 'ubuntu', REVISION, FIXTURES)
        with zipfile.ZipFile(windows) as archive:
            self.assertTrue(all(not name.endswith('/') for name in archive.namelist()))
            self.assertTrue(all(name.startswith('DenwaMate/') for name in archive.namelist()))
            win = {name.removeprefix('DenwaMate/'): archive.read(name) for name in archive.namelist()}
            self.assertEqual(len(win), len(archive.namelist()))
        with tarfile.open(ubuntu, 'r:gz') as archive:
            members = archive.getmembers()
            self.assertTrue(all(member.isfile() for member in members))
            self.assertTrue(all(member.name.startswith('DenwaMate/') for member in members))
            self.assertEqual(next(m.mode for m in members if m.name.endswith('.sh')), 0o755)
            lin = {m.name.removeprefix('DenwaMate/'): archive.extractfile(m).read() for m in members}
            self.assertEqual(len(lin), len(members))
        win_meta = json.loads(win.pop('DISTRIBUTION.json'))
        lin_meta = json.loads(lin.pop('DISTRIBUTION.json'))
        self.assertEqual(win, FIXTURES)
        self.assertEqual(lin, FIXTURES)
        self.assertEqual(win_meta['source_commit'], REVISION)
        self.assertEqual(lin_meta['source_commit'], REVISION)
        self.assertEqual(win_meta['files'], lin_meta['files'])
        self.assertEqual(win_meta['files'], {name: digest(data) for name, data in FIXTURES.items()})
        self.assertEqual((win_meta['target'], lin_meta['target']), ('windows', 'ubuntu'))

    def test_existing_output_and_invalid_paths_are_preserved(self):
        output = self.root / 'existing.zip'
        output.write_bytes(b'unchanged')
        with self.assertRaises(FileExistsError):
            distribution.write_bundle(output, 'windows', REVISION, FIXTURES)
        self.assertEqual(output.read_bytes(), b'unchanged')
        invalid = self.root / 'invalid.zip'
        with self.assertRaisesRegex(ValueError, 'invalid bundle path'):
            distribution.write_bundle(invalid, 'windows', REVISION, {'../private': b'not written'})
        self.assertFalse(invalid.exists())

    def test_workflow_requires_manual_same_commit_and_successful_packaging(self):
        text = (distribution.ROOT / '.github/workflows/distribution.yml').read_text(encoding='utf-8')
        self.assertIn('on:\n  workflow_dispatch:\n', text)
        self.assertNotIn('  push:', text)
        self.assertNotIn('  pull_request:', text)
        self.assertIn('ref: ${{ github.sha }}', text)
        self.assertIn('--revision "${{ github.sha }}"', text)
        self.assertIn('target: windows', text)
        self.assertIn('target: ubuntu', text)
        self.assertIn('if-no-files-found: error', text)
        self.assertIn('retention-days: 3', text)
        self.assertNotIn('always()', text)


if __name__ == '__main__':
    started = time.monotonic()
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(DistributionTests))
    print(f'ELAPSED: {time.monotonic() - started:.3f}s')
    print('対象外: 実Actions・実OS起動・実機・外部API・通話・プライバシー審査の代替')
    sys.exit(not result.wasSuccessful())

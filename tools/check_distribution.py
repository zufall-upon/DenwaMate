#!/usr/bin/env python3
"""Non-billing checks for distribution gates, Git input and archive layout."""
import ast
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time
from types import SimpleNamespace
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

    def test_real_head_cli_and_legacy_entrypoint_create_reviewed_archives(self):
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
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(output.is_file())
        output = self.root / 'old-interface.zip'
        result = subprocess.run([sys.executable, str(distribution.ROOT / 'tools/make_windows_bundle.py'), str(output)],
                                capture_output=True, text=True,
                                env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(output.is_file())

    def test_real_archives_have_complete_application_sources_and_safe_public_imports(self):
        revision = subprocess.check_output(['git', '-C', str(distribution.ROOT), 'rev-parse', 'HEAD'], text=True).strip()
        contents = distribution.git_sources(distribution.ROOT, revision, distribution.SOURCE_FILES, distribution.REVIEWED_SHA256)
        results = []
        all_modules = {path.stem for path in (distribution.ROOT / 'tools').glob('*.py')}
        shipped_modules = {Path(name).stem for name in contents if name.startswith('tools/') and name.endswith('.py')}
        for name, raw in contents.items():
            if name.endswith('.py'):
                tree = ast.parse(raw, filename=name)
                for node in ast.walk(tree):
                    modules = ([item.name for item in node.names] if isinstance(node, ast.Import) else
                               [node.module] if isinstance(node, ast.ImportFrom) else [])
                    for module in modules:
                        if module and module.split('.')[0] in all_modules:
                            self.assertIn(module.split('.')[0], shipped_modules, (name, node.lineno, module))
        for target in ('windows', 'ubuntu'):
            path = self.root / (target + '.archive')
            distribution.write_bundle(path, target, revision, contents)
            if target == 'windows':
                with zipfile.ZipFile(path) as archive:
                    entries = {name.removeprefix('DenwaMate/'): archive.read(name) for name in archive.namelist()}
            else:
                with tarfile.open(path) as archive:
                    entries = {member.name.removeprefix('DenwaMate/'): archive.extractfile(member).read()
                               for member in archive.getmembers()}
            metadata = json.loads(entries.pop('DISTRIBUTION.json'))
            self.assertEqual(entries, contents)
            self.assertEqual(set(entries), set(distribution.SOURCE_FILES))
            self.assertEqual(metadata['source_commit'], revision)
            self.assertEqual(metadata['files'], {name: digest(data) for name, data in contents.items()})
            results.append(entries)
            root = self.root / target
            root.mkdir(mode=0o700)
            for name, raw in entries.items():
                destination = root / name
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(raw)
            private = self.root / (target + '-private')
            private.mkdir(mode=0o700)
            env = {**os.environ, 'PYTHONDONTWRITEBYTECODE': '1', 'DENWAMATE_PRIVATE': str(private),
                   'DENWAMATE_REQUIRE_PRIOR_BUDGET': '1', 'PYTHONPATH': str(root / 'tools')}
            # Public application imports must work without the development-only
            # checks, desktop libraries, previous machine or private state.
            command = ('import api_budget, api_setup, poc_server, incoming_trial, mobile_profile, sip_registration; '
                       's=api_budget.snapshot(); assert not s["allowed"]; '
                       'assert s["attempts"] is None and s["actual_total_usd"] is None; '
                       'assert s["reason"] == "prior_history_required"')
            result = subprocess.run([sys.executable, '-B', '-c', command], cwd=root, env=env,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            for script in ('poc_server.py', 'incoming_trial.py', 'live_trial.py', 'budget_transfer.py',
                           'migrate_budget_baseline.py'):
                result = subprocess.run([sys.executable, '-B', str(root / 'tools' / script), '--help'],
                                        cwd=root, env=env, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, (script, result.stderr))
            self.assertFalse((private / 'budget-private').exists())
        self.assertEqual(*results)
        for excluded in ('tools/check_poc.py', 'tools/check_api_setup.py', 'tools/desktop_dots_trial.py',
                         'tools/dots_nonbilling_probe.py', 'docs/windows-poc.md', '.env', '.git'):
            self.assertNotIn(excluded, contents)
        text = contents['tools/api_budget.py'].decode()
        history = next(node for node in ast.parse(text).body if isinstance(node, ast.Assign) and
                       any(isinstance(item, ast.Name) and item.id == 'HISTORY' for item in node.targets))
        self.assertNotIsInstance(history.value, (ast.Tuple, ast.List))
        self.assertNotRegex(contents['web/index.html'].decode(), r'過去[0-9]+回')

    def test_missing_private_baseline_refuses_paid_start_without_losing_mock_opt_in(self):
        import api_budget
        import api_setup
        from private_store import PrivateKeyStore
        import threading
        mock = SimpleNamespace(call=None, state='idle', action_lock=threading.Lock())
        store = PrivateKeyStore(self.root / 'keys')
        self.addCleanup(store.close)
        ledger = api_budget.BudgetLedger(self.root / 'budget')
        settings = {'key': 'synthetic-key', 'model': 'gpt-live-1', 'voice': 'harema', 'backend': 'responses',
                    'backend_model': 'gpt-6-luna', 'elapsed': 300, 'usage': 420,
                    'live_consent': True, 'backend_consent': True, 'spec_reviewed': True}
        with patch.object(api_budget, '_BASELINE', None):
            setup = api_setup.TrialSetup(mock, key_store=store, budget_ledger=ledger)
            setup.prepare('owner', dict(settings))
            with patch.object(api_setup.live_trial, 'run') as run:
                with self.assertRaisesRegex(ValueError, 'budget is unresolved'):
                    setup.start('owner')
                run.assert_not_called()
            self.assertEqual(setup.phase, 'prepared')
            setup.cancel('owner')
            for action in (lambda: ledger.begin('gpt-live-1', 'gpt-6-luna'),
                           lambda: ledger.register_plan({}), lambda: ledger.reconcile({})):
                with self.assertRaises(api_budget.PriorBudgetRequired):
                    action()
            self.assertFalse(ledger.directory.exists())
            setup = api_setup.TrialSetup(mock, connector=lambda **_: None, key_store=store, budget_ledger=ledger)
            setup.prepare('owner', dict(settings))
            result = {'reason': 'test-stop', 'finalization': 'not-started', 'connection_attempts': 0,
                      'backend_usage': []}
            with patch.object(api_setup.live_trial, 'run', return_value=result) as run:
                setup.start('owner', nonbilling=True)
                setup.thread.join(timeout=5)
                self.assertFalse(setup.thread.is_alive())
                run.assert_called_once()
            self.assertEqual(setup.result['finalization'], 'not-started')
            self.assertFalse(ledger.directory.exists())

    def test_private_baseline_permissions_changes_and_exact_legacy_migration(self):
        import budget_baseline
        import api_budget
        old = {name: subprocess.check_output(['git', '-C', str(distribution.ROOT), 'show',
                                              '981e484a843eba8480510d5abe2cb30746602e6b:' + name])
               for name in ('tools/api_budget.py', 'tools/api_setup.py')}
        data = budget_baseline.from_legacy(old['tools/api_budget.py'], old['tools/api_setup.py'])
        tree = ast.parse(old['tools/api_budget.py'])
        original = {node.targets[0].id: ast.literal_eval(node.value) for node in tree.body
                    if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name) and
                    node.targets[0].id in ('HISTORY', 'HISTORY_EARLIEST', 'HISTORY_LATEST')}
        self.assertEqual(data['seconds'], list(original['HISTORY']))
        self.assertEqual((data['earliest'], data['latest']), (original['HISTORY_EARLIEST'], original['HISTORY_LATEST']))
        with self.assertRaisesRegex(ValueError, 'unsupported legacy'):
            budget_baseline.from_legacy(old['tools/api_budget.py'] + b'\n', old['tools/api_setup.py'])
        directory = self.root / 'baseline'
        budget_baseline.save_new(data, directory)
        self.assertEqual(budget_baseline.load(directory), data)
        with self.assertRaises(FileExistsError):
            budget_baseline.save_new(data, directory)
        ledger = api_budget.BudgetLedger(self.root / 'ledger')
        original_load = budget_baseline.load
        with patch.object(api_budget, '_BASELINE', data), \
                patch.object(api_budget, 'HISTORY', tuple(data['seconds'])), \
                patch.object(api_budget, 'HISTORY_EARLIEST', data['earliest']), \
                patch.object(api_budget, 'HISTORY_LATEST', data['latest']), \
                patch.object(budget_baseline, 'load', side_effect=lambda: original_load(directory)):
            ident = ledger.begin('gpt-live-1', 'gpt-6-luna')
            ledger.finish(ident, {'connection_attempts': 0, 'finalization': 'not-started',
                                  'usage_seconds': None, 'backend_usage': []})
            view = ledger.snapshot()
            self.assertEqual(view['attempts'], len(data['seconds']) + 1)
            self.assertEqual(view['live_usage_seconds'][:-1], data['seconds'])
            preserved = (ledger.directory / 'ledger.json').read_bytes()
        with patch.object(api_budget, '_BASELINE', data), patch.object(budget_baseline, 'load', return_value=None):
            with self.assertRaises(api_budget.PriorBudgetRequired):
                ledger.begin('gpt-live-1', 'gpt-6-luna')
        self.assertEqual((ledger.directory / 'ledger.json').read_bytes(), preserved)
        path = directory / 'baseline.json'
        path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, 'unsafe private'):
            budget_baseline.load(directory)
        path.chmod(0o600)
        link = directory / 'retained.json'
        path.rename(link)
        path.symlink_to(link)
        with self.assertRaises(OSError):
            budget_baseline.load(directory)

    def test_shared_runtime_preserves_helpers_and_development_module_identity(self):
        import check_poc
        import poc_runtime
        self.assertIs(check_poc, poc_runtime)
        old = subprocess.check_output(['git', '-C', str(distribution.ROOT), 'show', '981e484a843eba8480510d5abe2cb30746602e6b:tools/check_poc.py'])
        before = {node.name: ast.dump(node) for node in ast.parse(old).body
                  if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name != 'main'}
        after = {node.name: ast.dump(node) for node in ast.parse(Path(poc_runtime.__file__).read_text()).body
                 if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
        self.assertEqual(before, after)

    def test_private_baseline_content_changes_runtime_fingerprint(self):
        import api_budget
        import budget_baseline
        first = {'version': 1, 'seconds': [None, 12], 'earliest': '2025-01-01T00:00:00Z',
                 'latest': '2025-01-02T00:00:00Z', 'responses_min_calls': 1, 'live_capture_directory': None}
        with patch.object(budget_baseline, 'load', return_value=first):
            before = api_budget._runtime_fingerprint()
        for changed in ({**first, 'seconds': [None, 13]}, None):
            with patch.object(budget_baseline, 'load', return_value=changed):
                self.assertNotEqual(api_budget._runtime_fingerprint(), before)

    def test_existing_budget_public_regressions_preserve_the_prechange_oracle(self):
        tests = ('test_budget_unknown_boundary_and_paid_start',
                 'test_budget_reconciliation_scope_stale_boundary_and_recovery',
                 'test_developer_plan_rejection_failure_expiry_and_settings',
                 'test_budget_persistent_observations_duplicates_and_incomplete_usage',
                 'test_budget_observation_transfer_preserves_unknown_and_refuses_overwrite',
                 'test_aggregate_new_attempt_pending_conflict_and_atomic_admission',
                 'test_budget_new_attempt_not_covered_and_failed_save_stays_closed')
        private = self.root / 'isolated-private'
        private.mkdir(mode=0o700)
        result = subprocess.run([sys.executable, '-B', str(distribution.ROOT / 'tools/check_api_setup.py'),
                                 *('ApiSetupRegressionTests.' + name for name in tests)],
                                env={**os.environ, 'DENWAMATE_PRIVATE': str(private), 'TMPDIR': str(self.root),
                                     'PYTHONDONTWRITEBYTECODE': '1'}, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_unreviewed_manifest_cannot_create_output(self):
        with patch.object(distribution, 'REVIEWED_SHA256', {}):
            with self.assertRaisesRegex(ValueError, 'privacy review'):
                distribution.main(['ubuntu', str(self.root / 'blocked')])
        self.assertFalse((self.root / 'blocked').exists())

    def test_retained_local_bundles_if_present_match_current_source(self):
        revision = subprocess.check_output(['git', '-C', str(distribution.ROOT), 'rev-parse', 'HEAD'], text=True).strip()
        expected = distribution.git_sources(distribution.ROOT, revision, distribution.SOURCE_FILES, distribution.REVIEWED_SHA256)
        for name in ('DenwaMate-windows.zip', 'DenwaMate-ubuntu.tar.gz'):
            path = distribution.ROOT / 'packages' / name
            if not path.exists():
                continue
            if name.endswith('.zip'):
                with zipfile.ZipFile(path) as archive:
                    contents = {name.removeprefix('DenwaMate/'): archive.read(name) for name in archive.namelist()}
            else:
                with tarfile.open(path) as archive:
                    contents = {member.name.removeprefix('DenwaMate/'): archive.extractfile(member).read()
                                for member in archive.getmembers()}
            metadata = json.loads(contents.pop('DISTRIBUTION.json'))
            self.assertEqual(contents, expected)
            self.assertEqual(metadata['source_commit'], revision)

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

    def test_workflow_requires_manual_or_branch_push_same_commit_and_successful_packaging(self):
        text = (distribution.ROOT / '.github/workflows/distribution.yml').read_text(encoding='utf-8')
        triggers = text.split('\non:\n', 1)[1].split('\npermissions:', 1)[0]
        self.assertEqual(triggers, '  workflow_dispatch:\n  push:\n    branches:\n'
                         '      - distribution/windows-ubuntu\n')
        self.assertIn('permissions:\n  contents: read\n', text)
        self.assertIn('timeout-minutes: 10', text)
        self.assertIn('actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683', text)
        self.assertIn('actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02', text)
        self.assertIn('ref: ${{ github.sha }}', text)
        self.assertIn('persist-credentials: false', text)
        self.assertIn('--revision "${{ github.sha }}"', text)
        self.assertIn('os: windows-latest', text)
        self.assertIn('os: ubuntu-24.04', text)
        self.assertIn('target: windows', text)
        self.assertIn('target: ubuntu', text)
        self.assertIn('if-no-files-found: error', text)
        self.assertIn('retention-days: 3', text)
        self.assertNotIn('always()', text)
        documentation = (distribution.ROOT / 'docs/distribution.md').read_text(encoding='utf-8')
        self.assertIn('`distribution/windows-ubuntu`ブランチへのpushで自動起動', documentation)
        self.assertIn('手動の`workflow_dispatch`も保持', documentation)
        self.assertIn('他のブランチへのpush、タグ、pull requestでは自動起動しない', documentation)


if __name__ == '__main__':
    started = time.monotonic()
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(DistributionTests))
    print(f'ELAPSED: {time.monotonic() - started:.3f}s')
    print('対象外: 実Actions・実OS起動・実機・外部API・通話・プライバシー審査の代替')
    sys.exit(not result.wasSuccessful())

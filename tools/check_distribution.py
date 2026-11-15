#!/usr/bin/env python3
"""Non-billing checks for distribution gates, Git input and archive layout."""
import ast
import email.message
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import urllib.request
import urllib.response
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


def http_response(url, status, data=b'', location=None):
    headers = email.message.Message()
    if location:
        headers['Location'] = location
    response = urllib.response.addinfourl(io.BytesIO(data), headers, url, status)
    response.msg = 'OK'
    return response


class DistributionTests(unittest.TestCase):
    def setUp(self):
        temporary = Path.home() / '_temp' / 'DenwaMate-distribution'
        temporary.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix='distribution-check-', dir=temporary)
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def working_contents(self, revision):
        contents = {name: (distribution.ROOT / name).read_bytes() for name in distribution.SOURCE_FILES}
        contents.update(distribution.build_bridge(contents, revision))
        return contents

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
                                        env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}, timeout=120)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(output.is_file())
        output = self.root / 'old-interface.zip'
        result = subprocess.run([sys.executable, str(distribution.ROOT / 'tools/make_windows_bundle.py'), str(output)],
                                capture_output=True, text=True,
                                env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'}, timeout=120)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(output.is_file())

    def test_real_archives_have_complete_application_sources_and_safe_public_imports(self):
        revision = subprocess.check_output(['git', '-C', str(distribution.ROOT), 'rev-parse', 'HEAD'], text=True).strip()
        contents = distribution.git_sources(distribution.ROOT, revision, distribution.SOURCE_FILES, distribution.REVIEWED_SHA256)
        contents.update(distribution.build_bridge(contents, revision))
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
            self.assertEqual(set(entries), set(distribution.SOURCE_FILES) | {'libexec/bridge', 'BRIDGE-BUILD.json'})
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

    def test_bridge_build_provenance_and_revalidation_before_each_use(self):
        import installer
        import poc_server
        revision = 'f' * 40
        contents = self.working_contents(revision)
        record = json.loads(contents['BRIDGE-BUILD.json'])
        self.assertEqual(record['source_commit'], revision)
        self.assertEqual(record['source_sha256'], digest(contents['src/main.rs']))
        self.assertEqual(record['binary_sha256'], digest(contents['libexec/bridge']))
        self.assertIn('1.93.1', record['rustc'])
        self.assertEqual(record['needed'], ['libc.so.6', 'libgcc_s.so.1'])
        archive = self.root / 'bridge-test.tar.gz'
        distribution.write_bundle(archive, 'ubuntu', revision, contents)
        with tarfile.open(archive) as bundle:
            bundle.extractall(self.root, filter='data')
        package = self.root / 'DenwaMate'
        data, raw = installer.bundle(package)
        installer.verify_source(package, data)
        class Human:
            closed = False
            port = 12346
            def close(self):
                self.closed = True
        human = Human()
        with patch.object(poc_server.lab, 'ROOT', package), patch.dict(os.environ, {
                'DENWAMATE_INSTALLED_MANIFEST_SHA256': digest(raw)}):
            console = poc_server.Console(self.root, human_factory=lambda: human)
            self.assertEqual(console.binary, package / 'libexec/bridge')
            processes = []
            try:
                peer, bridge, audio_port, control_port = console.prepare_media(self.root, 'tone', processes,
                                                                                deferred_ai_port=12345)
                self.assertIsNone(peer)
                self.assertGreater(audio_port, 0)
                self.assertEqual(poc_server.lab.send_control(control_port, 'STOP'), 'stopping')
                self.assertEqual(bridge.wait(timeout=10), 0)
                bridge.stdout.close()
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.terminate()
                        process.wait(timeout=10)
            # The mode and expected manifest are captured at creation, not
            # changed by a later environment modification.
            os.environ['DENWAMATE_INSTALLED_MANIFEST_SHA256'] = '0' * 64
            console.binary.write_bytes(console.binary.read_bytes() + b'altered')
            with patch.object(poc_server.subprocess, 'Popen') as spawn:
                with self.assertRaisesRegex(RuntimeError, 'Packaged bridge changed'):
                    console.prepare_media(self.root, 'tone', [], deferred_ai_port=1)
                spawn.assert_not_called()
            human.close()
        self.assertTrue(human.closed)
        # Even a self-consistent file hash cannot make a build record claiming
        # a different source commit match this distribution.
        record['source_commit'] = 'e' * 40
        changed = (json.dumps(record, sort_keys=True) + '\n').encode()
        (package / 'BRIDGE-BUILD.json').write_bytes(changed)
        data['files']['BRIDGE-BUILD.json'] = digest(changed)
        (package / 'libexec/bridge').write_bytes(contents['libexec/bridge'])
        with self.assertRaisesRegex(RuntimeError, 'Invalid bridge build record'):
            installer.verify_bridge(package, data)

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
            self.assertEqual(metadata['files'], {name: digest(raw) for name, raw in contents.items()})
            if metadata['source_commit'] == revision:
                self.assertEqual({name: contents[name] for name in expected}, expected)
                self.assertEqual(set(contents), set(expected) | {'libexec/bridge', 'BRIDGE-BUILD.json'})

    def test_real_package_install_start_uninstall_and_data_preservation(self):
        """Exercise committed-blob CLI archives through their public shell entrances."""
        revision = subprocess.check_output(['git', '-C', str(distribution.ROOT), 'rev-parse', 'HEAD'], text=True).strip()
        contents = {name: (distribution.ROOT / name).read_bytes() for name in distribution.SOURCE_FILES}
        self.assertEqual({name: digest(raw) for name, raw in contents.items()}, distribution.REVIEWED_SHA256)
        # Reuse the compatible pre-existing runtime if present; otherwise exercise
        # the actual online private preparation on the supported Ubuntu host.
        prior_runtime = Path.home() / '_temp/DenwaMate/.sortie-env/runtime'
        if os.environ.get('DENWAMATE_TEST_FORCE_DOWNLOAD') == '1':
            prior_runtime = None
        elif not prior_runtime.is_dir():
            prior_runtime = None
        for target in ('ubuntu', 'windows'):
            with self.subTest(target=target):
                package_dir = os.environ.get('DENWAMATE_TEST_PACKAGE_DIR')
                if package_dir:
                    extension = 'tar.gz' if target == 'ubuntu' else 'zip'
                    archive_path = Path(package_dir) / f'DenwaMate-{revision}-{target}.{extension}'
                    self.assertTrue(archive_path.is_file(), archive_path)
                else:
                    archive_path = self.root / (target + '.archive')
                    result = subprocess.run([sys.executable, str(distribution.ROOT / 'tools/make_distribution.py'),
                                             target, str(archive_path), '--revision', revision],
                                            capture_output=True, text=True, timeout=120)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                extracted = self.root / (target + ' package with spaces')
                extracted.mkdir()
                if target == 'windows':
                    with zipfile.ZipFile(archive_path) as archive:
                        archive.extractall(extracted)
                else:
                    with tarfile.open(archive_path) as archive:
                        archive.extractall(extracted, filter='data')
                package = extracted / 'DenwaMate'
                home = self.root / (target + ' home')
                home.mkdir(mode=0o700)
                private = home / 'private data'
                private.mkdir(mode=0o700)
                for name in ('budget-private/baseline.json', 'budget-private/ledger.json',
                             'recordings/recording.wav', 'history/history.json', 'settings/.env'):
                    item = private / name
                    item.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    item.write_text('synthetic private sentinel')
                root = home / 'installed versions'
                root.mkdir(mode=0o700)
                (root / 'versions').mkdir(mode=0o700)
                other = root / 'versions' / ('b' * 40)
                other.mkdir(mode=0o700)
                (other / 'keep').write_text('other version')
                env = {**os.environ, 'HOME': str(home), 'DENWAMATE_INSTALL_ROOT': str(root),
                       'DENWAMATE_PRIVATE': str(private), 'PYTHONDONTWRITEBYTECODE': '1'}
                # A newly provisioned or cache-cleaned OS need not have any APT
                # indexes. Never prime or modify the host indexes for install.
                apt_lists = home / 'empty apt lists'
                apt_lists.mkdir(mode=0o700)
                apt_config = home / 'empty apt.conf'
                apt_config.write_text('Dir::State::Lists ' + json.dumps(str(apt_lists)) + ';\n'
                                      'Dir::Cache::pkgcache "";\nDir::Cache::srcpkgcache "";\n')
                env['APT_CONFIG'] = str(apt_config)
                def index_state():
                    return {str(path): (path.stat().st_ino, path.stat().st_size, path.stat().st_mtime_ns)
                            for path in Path('/var/lib/apt/lists').rglob('*') if path.is_file()}
                system_indexes = index_state()
                env.pop('DENWAMATE_RUNTIME', None)
                if prior_runtime:
                    env['DENWAMATE_RUNTIME'] = str(prior_runtime)

                # PATH contains actual OS tools but no compiler names. In the
                # local test, mount over absolute compiler paths too, including
                # the rustc in a reused legacy runtime. CI additionally runs
                # this same test inside a compiler-free Ubuntu container.
                bin_dir = home / 'no compiler tools'
                bin_dir.mkdir(mode=0o700)
                for name in ('sh', 'dirname', 'python3', 'dpkg', 'dpkg-deb', 'apt-get', 'ldd',
                             'ldconfig', 'tar', 'xz', 'zstd', 'gzip', 'ar', 'sed', 'grep',
                             'cat', 'uname', 'mkdir', 'rm', 'chmod', 'gpgv', 'find', 'sort'):
                    executable = shutil.which(name)
                    if executable:
                        (bin_dir / name).symlink_to(executable)
                env['PATH'] = str(bin_dir)
                self.assertIsNone(shutil.which('cc', path=env['PATH']))
                self.assertIsNone(shutil.which('rustc', path=env['PATH']))
                isolation = os.environ.get('DENWAMATE_TEST_COMPILER_ISOLATION', 'bwrap')
                launcher = []
                if isolation == 'bwrap':
                    bubblewrap = shutil.which('bwrap')
                    self.assertIsNotNone(bubblewrap, 'bwrap is required for the compiler-free local test')
                    launcher = [bubblewrap, '--bind', '/', '/', '--dev', '/dev', '--proc', '/proc']
                    candidates = [Path('/usr/bin/cc'), Path('/usr/bin/gcc'), Path('/usr/bin/rustc')]
                    if prior_runtime:
                        candidates.append(prior_runtime / 'usr/lib/rust-1.93/bin/rustc')
                    masked = set()
                    for candidate in candidates:
                        if candidate.exists():
                            resolved = str(candidate.resolve())
                            if resolved not in masked:
                                launcher.extend(['--ro-bind', '/dev/null', resolved])
                                masked.add(resolved)
                    launcher += ['--', '/bin/sh', '-c',
                                 'test ! -x /usr/bin/cc && test ! -x /usr/bin/gcc && '
                                 'test ! -x /usr/bin/rustc && exec "$@"', 'compiler-free']
                elif isolation == 'physical':
                    self.assertFalse(Path('/usr/bin/cc').exists())
                    self.assertFalse(Path('/usr/bin/gcc').exists())
                    self.assertFalse(Path('/usr/bin/rustc').exists())
                    self.assertIsNone(prior_runtime)
                else:
                    self.assertEqual(isolation, 'external')

                def run(script, *, environment=env):
                    return subprocess.run([*launcher, '/bin/sh', str(script)], env=environment,
                                          capture_output=True, text=True, timeout=480)

                installed = root / 'versions' / revision
                bridge = package / 'libexec/bridge'
                original_bridge = bridge.read_bytes()
                bridge.write_bytes(original_bridge + b'altered')
                result = run(package / 'install.sh')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Distribution file changed: libexec/bridge', result.stderr)
                self.assertFalse(installed.exists())
                bridge.write_bytes(original_bridge)
                result = run(package / 'install.sh')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue((installed / 'uninstall.sh').is_file())
                if prior_runtime is None:
                    self.assertFalse((private / '.sortie-env/runtime/usr/lib/rust-1.93/bin/rustc').exists())
                result = run(package / 'install.sh')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                installed_bridge = installed / 'libexec/bridge'
                installed_bridge.write_bytes(original_bridge + b'altered')
                result = run(package / 'start.sh')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Owned file was replaced or changed', result.stderr)
                result = run(package / 'uninstall.sh')
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(installed.exists())
                installed_bridge.write_bytes(original_bridge)
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1', 0))
                    port = sock.getsockname()[1]
                changed_private = home / 'should not be used at start'
                start_env = {**env, 'DENWAMATE_PRIVATE': str(changed_private), 'DENWAMATE_PORT': str(port)}
                process = subprocess.Popen([*launcher, '/bin/sh', str(package / 'start.sh')], env=start_env,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                           start_new_session=True)
                try:
                    deadline = time.monotonic() + 90
                    response = None
                    while time.monotonic() < deadline and process.poll() is None:
                        try:
                            with urllib.request.urlopen(f'http://127.0.0.1:{port}/', timeout=1) as reply:
                                response = reply.read()
                            break
                        except OSError:
                            time.sleep(0.2)
                    self.assertIsNotNone(response, 'installed server did not become ready')
                    self.assertIn(b'DenwaMate', response)
                    self.assertTrue((private / 'runs').is_dir())
                    self.assertFalse(changed_private.exists())
                    result = run(package / 'uninstall.sh')
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('running or being changed', result.stderr)
                    self.assertIsNone(process.poll())
                    self.assertTrue(installed.is_dir())
                    lock = root / 'locks' / (revision + '.lock')
                    held_lock = root / 'locks' / (revision + '.held')
                    lock.rename(held_lock)
                    lock.write_bytes(b'')
                    result = run(package / 'uninstall.sh')
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('lock was replaced', result.stderr)
                    lock.unlink()
                    held_lock.rename(lock)
                finally:
                    if process.poll() is None:
                        os.killpg(process.pid, signal.SIGTERM)
                    try:
                        out, err = process.communicate(timeout=15)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        out, err = process.communicate(timeout=10)
                        self.fail('owned server did not stop: ' + out + err)
                self.assertIn(process.returncode, (0, -signal.SIGTERM) if launcher else (0,), out + err)
                # Refuse changed, replaced, symlinked and unrecorded content.
                held_version = root / 'versions' / (target + '-held')
                installed.rename(held_version)
                installed.mkdir(mode=0o700)
                (installed / 'sentinel').write_text('replacement')
                result = run(package / 'uninstall.sh')
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((installed / 'sentinel').read_text(), 'replacement')
                (installed / 'sentinel').unlink()
                installed.rmdir()
                held_version.rename(installed)
                receipt = root / 'receipts' / (revision + '.json')
                receipt_original = receipt.read_bytes()
                corrupted = json.loads(receipt_original)
                corrupted['files']['../../outside-sentinel'] = {'identity': [0, 0], 'sha256': '0' * 64}
                receipt.write_text(json.dumps(corrupted))
                result = run(package / 'uninstall.sh')
                self.assertNotEqual(result.returncode, 0)
                receipt.write_bytes(receipt_original)
                item = installed / 'web/app.js'
                original = item.read_bytes()
                item.write_bytes(b'changed')
                result = run(package / 'uninstall.sh')
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(item.read_bytes(), b'changed')
                item.write_bytes(original)
                retained = self.root / (target + '-original-app')
                item.rename(retained)
                item.write_bytes(original)
                result = run(package / 'uninstall.sh')
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                item.unlink()
                retained.rename(item)
                item.rename(retained)
                outside = home / 'outside-sentinel'
                outside.write_text('do not touch')
                item.symlink_to(outside)
                result = run(package / 'uninstall.sh')
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(outside.read_text(), 'do not touch')
                item.unlink()
                retained.rename(item)
                unknown = installed / 'user file'
                unknown.write_text('preserve')
                result = run(package / 'uninstall.sh')
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(unknown.read_text(), 'preserve')
                unknown.unlink()
                # Installed uninstaller remains usable without the package.
                result = run(installed / 'uninstall.sh')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(installed.exists())
                self.assertEqual(run(package / 'uninstall.sh').returncode, 0)
                self.assertEqual(list(apt_lists.iterdir()), [])
                self.assertEqual(index_state(), system_indexes)
                self.assertEqual((other / 'keep').read_text(), 'other version')
                for name in ('budget-private/baseline.json', 'budget-private/ledger.json',
                             'recordings/recording.wav', 'history/history.json', 'settings/.env'):
                    self.assertEqual((private / name).read_text(), 'synthetic private sentinel')
                # A recorded but partially missing installation is removable.
                result = run(package / 'install.sh')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                (installed / 'web/app.js').unlink()
                receipt = root / 'receipts' / (revision + '.json')
                record = json.loads(receipt.read_text())
                record['complete'] = False
                receipt.write_text(json.dumps(record))
                result = run(package / 'uninstall.sh')
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertFalse(installed.exists())

    def test_missing_websockets_is_prepared_privately_without_overwriting_existing_python(self):
        revision = 'd' * 40
        contents = self.working_contents(revision)
        archive = self.root / 'wheel-package.tar.gz'
        distribution.write_bundle(archive, 'ubuntu', revision, contents)
        with tarfile.open(archive) as bundle:
            bundle.extractall(self.root, filter='data')
        package = self.root / 'DenwaMate'
        home = self.root / 'wheel home'
        home.mkdir(mode=0o700)
        private = home / 'private'
        private.mkdir(mode=0o700)
        bin_dir = home / 'bin'
        bin_dir.mkdir(mode=0o700)
        shim = bin_dir / 'python3'
        shim.write_text('#!/bin/sh\nexec ' + sys.executable + ' -S "$@"\n')
        shim.chmod(0o700)
        root = home / 'install'
        env = {**os.environ, 'HOME': str(home), 'PATH': str(bin_dir) + os.pathsep + os.environ['PATH'],
               'DENWAMATE_PRIVATE': str(private), 'DENWAMATE_INSTALL_ROOT': str(root), 'PYTHONDONTWRITEBYTECODE': '1'}
        env.pop('PYTHONPATH', None)
        env.pop('DENWAMATE_RUNTIME', None)
        prior_runtime = Path.home() / '_temp/DenwaMate/.sortie-env/runtime'
        if prior_runtime.is_dir():
            env['DENWAMATE_RUNTIME'] = str(prior_runtime)
        def run(action):
            return subprocess.run(['sh', str(package / (action + '.sh'))], env=env,
                                  capture_output=True, text=True, timeout=480)
        result = run('install')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        pythonpath = private / '.sortie-env/websockets-15.0.1'
        self.assertTrue((pythonpath / 'websockets/__init__.py').is_file())
        self.assertTrue((pythonpath / 'websockets-15.0.1.dist-info/LICENSE').is_file())
        self.assertFalse((private / '.sortie-env/python').exists())
        result = run('install')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        result = run('uninstall')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((pythonpath / 'websockets/__init__.py').is_file())

    def test_installer_refuses_incompatible_existing_python_and_runtime(self):
        import installer_deps
        revision = 'c' * 40
        contents = self.working_contents(revision)
        archive = self.root / 'package.tar.gz'
        distribution.write_bundle(archive, 'ubuntu', revision, contents)
        with tarfile.open(archive) as bundle:
            bundle.extractall(self.root, filter='data')
        package = self.root / 'DenwaMate'
        private = self.root / 'private'
        private.mkdir(mode=0o700)
        runtime = self.root / 'existing runtime'
        runtime.mkdir()
        (runtime / 'sentinel').write_text('preserve')
        env = {**os.environ, 'HOME': str(self.root), 'DENWAMATE_PRIVATE': str(private),
               'DENWAMATE_INSTALL_ROOT': str(self.root / 'install'), 'DENWAMATE_RUNTIME': str(runtime),
               'PYTHONDONTWRITEBYTECODE': '1'}
        result = subprocess.run(['sh', str(package / 'install.sh')], env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('incomplete or incompatible', result.stderr)
        self.assertEqual((runtime / 'sentinel').read_text(), 'preserve')
        self.assertFalse((self.root / 'install').exists())
        bad = self.root / 'bad-python' / 'websockets'
        bad.mkdir(parents=True)
        (bad / '__init__.py').write_text('__version__ = "0.0"\n')
        result = subprocess.run(['sh', str(package / 'install.sh')], env={**env, 'PYTHONPATH': str(bad.parent)},
                                capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('incompatible or broken', result.stderr)
        self.assertEqual((bad / '__init__.py').read_text(), '__version__ = "0.0"\n')
        self.assertFalse((private / '.sortie-env/websockets-15.0.1').exists())
        # A SONAME reported as installed is not "missing", even if that
        # library is broken. Do not fetch a private replacement for it.
        isolated = self.root / 'library selection'
        isolated.mkdir(mode=0o700)
        selection = []
        def select(args, **kwargs):
            if args[:2] == ['ldconfig', '-p']:
                return subprocess.CompletedProcess(args, 0, stdout='libcap.so.2 (libc6,x86-64) => /broken/libcap.so.2\n')
            self.fail('unexpected dependency selection command')
        def refuse_download(directory, packages):
            selection.extend(package for package, _ in packages)
            raise RuntimeError('stop after dependency selection')
        with patch.object(installer_deps.subprocess, 'run', side_effect=select), \
                patch.object(installer_deps, 'download_debs', side_effect=refuse_download):
            with self.assertRaisesRegex(RuntimeError, 'stop after dependency selection'):
                installer_deps.prepare_runtime(isolated)
        self.assertIn('liburiparser1=0.9.8+dfsg-2build1', selection)
        self.assertNotIn('libcap2=1:2.75-10ubuntu2', selection)
        self.assertFalse((isolated / '.sortie-env/runtime').exists())
        self.assertEqual((runtime / 'sentinel').read_text(), 'preserve')
        with patch.object(installer_deps.subprocess, 'run', side_effect=select) as commands, \
                patch.object(installer_deps, 'download_https', return_value=b'altered package'):
            with self.assertRaisesRegex(RuntimeError, 'package hash mismatch'):
                installer_deps.prepare_runtime(isolated)
        self.assertEqual([call.args[0] for call in commands.call_args_list], [['ldconfig', '-p']])
        self.assertFalse((isolated / '.sortie-env/runtime').exists())

        # Preserve loader diagnostics from an incompatible existing runtime.
        broken = self.root / 'broken runtime'
        for name in ('usr/sbin/asterisk', 'usr/lib/x86_64-linux-gnu/asterisk/modules/app_audiosocket.so',
                     'usr/lib/x86_64-linux-gnu/asterisk/modules/chan_pjsip.so',
                     'usr/share/asterisk/documentation/core-en_US.xml'):
            item = broken / name
            item.parent.mkdir(parents=True, exist_ok=True)
            item.write_text('fixture')
        failure = subprocess.CompletedProcess(['ldd'], 1, stdout='', stderr='libcap.so.2: file too short\n')
        with patch.object(installer_deps.subprocess, 'run', return_value=failure) as probe:
            with self.assertRaisesRegex(RuntimeError, 'libcap.so.2: file too short'):
                installer_deps.runtime_ok(broken)
        self.assertEqual(probe.call_args.args[0][0], 'ldd')
        self.assertEqual((broken / 'usr/sbin/asterisk').read_text(), 'fixture')

    def test_pinned_deb_and_wheel_follow_https_redirects_and_refuse_downgrades(self):
        import installer_deps
        package = installer_deps.APT_PACKAGES[0]
        deb_url = 'https://archive.ubuntu.com/ubuntu/' + installer_deps.PACKAGE_PATHS[package]
        deb = b'synthetic deb contents'
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('websockets/__init__.py', 'synthetic wheel')
        wheel = buffer.getvalue()

        for kind, initial, content in (('deb', deb_url, deb), ('wheel', installer_deps.WHEEL_URL, wheel)):
            with self.subTest(kind=kind, destination='https'):
                visited = []
                destination = 'https://redirect.invalid/' + kind
                def https_open(handler, request):
                    visited.append(request.full_url)
                    if request.full_url == initial:
                        return http_response(request.full_url, 302, location=destination)
                    self.assertEqual(request.full_url, destination)
                    return http_response(request.full_url, 200, content)
                directory = self.root / ('success-' + kind)
                directory.mkdir(mode=0o700)
                with patch.object(urllib.request, 'getproxies', return_value={}), \
                        patch.object(urllib.request.HTTPSHandler, 'https_open', new=https_open), \
                        patch.object(urllib.request.HTTPHandler, 'http_open', side_effect=AssertionError('HTTP contacted')):
                    if kind == 'deb':
                        installer_deps.download_debs(directory, [(package, digest(content))])
                        self.assertEqual((directory / installer_deps.PACKAGE_PATHS[package].rsplit('/', 1)[1]).read_bytes(), content)
                    else:
                        with patch.object(installer_deps, 'WHEEL_SHA256', digest(content)), \
                                patch.object(installer_deps, 'python_status', side_effect=[(10, ''), (0, '')]):
                            _, target = installer_deps.prepare_python(directory)
                        self.assertEqual((target / 'websockets/__init__.py').read_text(), 'synthetic wheel')
                        self.assertEqual(list((directory / '.sortie-env').glob('*stage-*')), [])
                self.assertEqual(visited, [initial, destination])

            for scheme in ('http', 'ftp'):
                with self.subTest(kind=kind, destination=scheme):
                    visited = []
                    def redirect(handler, request):
                        visited.append(request.full_url)
                        if scheme == 'http' and request.full_url == initial:
                            return http_response(request.full_url, 302, location='https://redirect.invalid/next')
                        return http_response(request.full_url, 302, location=scheme + '://insecure.invalid/asset')
                    directory = self.root / ('refused-' + kind + '-' + scheme)
                    directory.mkdir(mode=0o700)
                    with patch.object(urllib.request, 'getproxies', return_value={}), \
                            patch.object(urllib.request.HTTPSHandler, 'https_open', new=redirect), \
                            patch.object(urllib.request.HTTPHandler, 'http_open', side_effect=AssertionError('HTTP contacted')), \
                            patch.object(urllib.request.FTPHandler, 'ftp_open', side_effect=AssertionError('FTP contacted')):
                        with self.assertRaisesRegex(RuntimeError, 'Non-HTTPS dependency redirect refused'):
                            if kind == 'deb':
                                installer_deps.download_debs(directory, [(package, digest(content))])
                            else:
                                with patch.object(installer_deps, 'python_status', return_value=(10, '')):
                                    installer_deps.prepare_python(directory)
                    self.assertEqual(visited, [initial, 'https://redirect.invalid/next'] if scheme == 'http' else [initial])
                    if kind == 'deb':
                        self.assertEqual(list(directory.iterdir()), [])
                    else:
                        self.assertEqual(list((directory / '.sortie-env').iterdir()), [])

        with self.assertRaisesRegex(RuntimeError, 'Non-HTTPS dependency URL refused'):
            installer_deps.download_https('http://insecure.invalid/asset', 100, 'fixture')

    def test_dependency_size_limits_are_enforced_before_storage_or_extraction(self):
        import installer_deps
        package = installer_deps.APT_PACKAGES[0]
        for kind, limit in (('deb', 16_000_000), ('wheel', 4_000_000)):
            with self.subTest(kind=kind):
                reads = []
                class TrackedBytes(io.BytesIO):
                    def read(self, size=-1):
                        reads.append(size)
                        return super().read(size)
                def https_open(handler, request):
                    response = urllib.response.addinfourl(TrackedBytes(b'x' * (limit + 2)),
                                                          email.message.Message(), request.full_url, 200)
                    response.msg = 'OK'
                    return response
                directory = self.root / ('oversized-' + kind)
                directory.mkdir(mode=0o700)
                with patch.object(urllib.request, 'getproxies', return_value={}), \
                        patch.object(urllib.request.HTTPSHandler, 'https_open', new=https_open):
                    with self.assertRaisesRegex(RuntimeError, 'oversized download'):
                        if kind == 'deb':
                            installer_deps.download_debs(directory, [(package, '0' * 64)])
                        else:
                            with patch.object(installer_deps, 'python_status', return_value=(10, '')), \
                                    patch.object(installer_deps.zipfile, 'ZipFile', side_effect=AssertionError('extracted')):
                                installer_deps.prepare_python(directory)
                self.assertEqual(reads, [limit + 1])
                remaining = directory / '.sortie-env' if kind == 'wheel' else directory
                self.assertEqual(list(remaining.iterdir()), [])

    def test_dependency_opener_uses_current_proxy_settings_per_call(self):
        import installer_deps
        proxy_hosts = []
        def https_open(handler, request):
            proxy_hosts.append(request.host)
            return http_response(request.full_url, 200, b'fixture')
        previous_opener = urllib.request._opener
        with patch.object(urllib.request, 'getproxies', side_effect=[
                {'https': 'http://first.invalid:8080'}, {'https': 'http://second.invalid:8080'}]) as proxies, \
                patch.object(urllib.request, 'proxy_bypass', return_value=False), \
                patch.object(urllib.request.HTTPSHandler, 'https_open', new=https_open):
            self.assertEqual(installer_deps.download_https('https://example.invalid/a', 7, 'fixture'), b'fixture')
            self.assertEqual(installer_deps.download_https('https://example.invalid/b', 7, 'fixture'), b'fixture')
        self.assertEqual(proxies.call_count, 2)
        self.assertEqual(proxy_hosts, ['first.invalid:8080', 'second.invalid:8080'])
        self.assertIs(urllib.request._opener, previous_opener)

    def test_public_install_reports_dependency_failures_and_preserves_data(self):
        revision = 'f' * 40
        contents = self.working_contents(revision)
        packages = {}
        for target in ('ubuntu', 'windows'):
            archive_path = self.root / ('failures-' + target)
            distribution.write_bundle(archive_path, target, revision, contents)
            destination = self.root / ('extracted-' + target)
            if target == 'ubuntu':
                with tarfile.open(archive_path) as archive:
                    archive.extractall(destination, filter='data')
            else:
                with zipfile.ZipFile(archive_path) as archive:
                    archive.extractall(destination)
            packages[target] = destination / 'DenwaMate'

        hook = self.root / 'transport hook'
        hook.mkdir()
        (hook / 'sitecustomize.py').write_text('''\
import email.message, http.client, io, os, sys, urllib.request, urllib.response
sys.path.insert(0, os.environ['FAKE_TOOLS'])
import installer_deps
installer_deps.python_status = lambda *args: (10 if os.environ['FAKE_STAGE'] == 'wheel' else 0, '')
urllib.request.getproxies = lambda: {}
class BrokenRead(io.BytesIO):
    def read(self, size=-1):
        raise http.client.IncompleteRead(b'partial', 12)
def fake_https(handler, request):
    kind = os.environ['FAKE_ERROR']
    if kind == 'timeout':
        raise TimeoutError('synthetic timeout')
    status = 404 if kind == '404' else 200
    body = BrokenRead() if kind == 'incomplete' else io.BytesIO(b'synthetic incorrect bytes')
    result = urllib.response.addinfourl(body, email.message.Message(), request.full_url, status)
    result.msg = 'Not Found' if status == 404 else 'OK'
    return result
urllib.request.HTTPSHandler.https_open = fake_https
''')
        cases = (('ubuntu', 'wheel', '404', 'HTTP 404'),
                 ('windows', 'deb', 'timeout', 'synthetic timeout'),
                 ('ubuntu', 'wheel', 'hash', 'hash mismatch'),
                 ('windows', 'deb', 'hash', 'hash mismatch'),
                 ('ubuntu', 'deb', 'incomplete', 'IncompleteRead'))
        for target, stage, kind, diagnostic in cases:
            with self.subTest(target=target, stage=stage, error=kind):
                home = self.root / ('failure-' + target + '-' + stage + '-' + kind)
                home.mkdir(mode=0o700)
                private = home / 'private'
                private.mkdir(mode=0o700)
                (private / '.sortie-env').mkdir(mode=0o700)
                for name in ('budget-private/baseline.json', 'budget-private/ledger.json',
                             'recordings/recording.wav', 'history/history.json', 'settings/.env',
                             '.sortie-env/existing/keep'):
                    path = private / name
                    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    path.write_text('preserve')
                root = home / 'installed versions'
                other = root / 'versions' / ('b' * 40)
                other.mkdir(mode=0o700, parents=True)
                (other / 'keep').write_text('other version')
                package = packages[target]
                env = {**os.environ, 'HOME': str(home), 'DENWAMATE_PRIVATE': str(private),
                       'DENWAMATE_INSTALL_ROOT': str(root), 'PYTHONPATH': str(hook),
                       'PYTHONDONTWRITEBYTECODE': '1', 'FAKE_TOOLS': str(package / 'tools'),
                       'FAKE_STAGE': stage, 'FAKE_ERROR': kind}
                env.pop('DENWAMATE_RUNTIME', None)
                result = subprocess.run(['sh', str(package / 'install.sh')], env=env,
                                        capture_output=True, text=True, timeout=30)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('DenwaMate:', result.stderr)
                self.assertIn(diagnostic, result.stderr)
                self.assertIn('retry', result.stderr.lower())
                self.assertIn('Existing data and dependencies were not replaced', result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                self.assertFalse((root / 'versions' / revision).exists())
                self.assertEqual((other / 'keep').read_text(), 'other version')
                self.assertEqual((private / '.sortie-env').stat().st_mode & 0o777, 0o700)
                self.assertEqual([path.name for path in (private / '.sortie-env').iterdir()], ['existing'])
                for name in ('budget-private/baseline.json', 'budget-private/ledger.json',
                             'recordings/recording.wav', 'history/history.json', 'settings/.env',
                             '.sortie-env/existing/keep'):
                    self.assertEqual((private / name).read_text(), 'preserve')

    def test_missing_transitive_library_is_downloaded_into_private_runtime(self):
        revision = 'e' * 40
        contents = self.working_contents(revision)
        archive = self.root / 'library-package.tar.gz'
        distribution.write_bundle(archive, 'ubuntu', revision, contents)
        with tarfile.open(archive) as bundle:
            bundle.extractall(self.root, filter='data')
        package = self.root / 'DenwaMate'
        home = self.root / 'library home'
        home.mkdir(mode=0o700)
        private = home / 'private'
        private.mkdir(mode=0o700)
        bin_dir = home / 'bin'
        bin_dir.mkdir(mode=0o700)
        shim = bin_dir / 'ldconfig'
        original = shutil.which('ldconfig')
        self.assertIsNotNone(original)
        cache = subprocess.check_output([original, '-p'], text=True)
        cap_available = any(line.split()[0] == 'libcap.so.2' for line in cache.splitlines() if '=>' in line)
        shim.write_text('#!/bin/sh\n"' + original + '" -p | grep -v "liburiparser.so.1 "\n')
        shim.chmod(0o700)
        env = {**os.environ, 'HOME': str(home), 'PATH': str(bin_dir) + os.pathsep + os.environ['PATH'],
               'DENWAMATE_PRIVATE': str(private), 'DENWAMATE_INSTALL_ROOT': str(home / 'install'),
               'PYTHONDONTWRITEBYTECODE': '1'}
        env.pop('DENWAMATE_RUNTIME', None)
        result = subprocess.run(['sh', str(package / 'install.sh')], env=env, capture_output=True, text=True, timeout=480)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        library = private / '.sortie-env/runtime/usr/lib/x86_64-linux-gnu/liburiparser.so.1'
        self.assertTrue(library.is_file())
        cap = private / '.sortie-env/runtime/usr/lib/x86_64-linux-gnu/libcap.so.2'
        self.assertEqual(cap.is_file(), not cap_available)
        self.assertFalse((private / '.sortie-env/runtime/usr/lib/rust-1.93/bin/rustc').exists())
        result = subprocess.run(['sh', str(package / 'uninstall.sh')], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(library.is_file())
        self.assertEqual(cap.is_file(), not cap_available)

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
        self.assertIn('timeout-minutes: 15', text)
        self.assertIn('actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683', text)
        self.assertIn('actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02', text)
        self.assertIn('ref: ${{ github.sha }}', text)
        self.assertIn('persist-credentials: false', text)
        self.assertIn('--revision "${{ github.sha }}"', text)
        self.assertIn('runs-on: windows-latest', text)
        self.assertIn('runs-on: ubuntu-24.04', text)
        self.assertIn('--also-windows', text)
        self.assertIn('DENWAMATE_TEST_COMPILER_ISOLATION=physical', text)
        self.assertIn('DENWAMATE_TEST_PACKAGE_DIR=/out', text)
        self.assertIn('tools/check_windows_entrances.ps1', text)
        self.assertIn('ubuntu:26.04', text)
        self.assertIn('python3 tools/check_distribution.py', text)
        self.assertIn('if-no-files-found: error', text)
        self.assertIn('retention-days: 3', text)
        self.assertNotIn('always()', text)
        documentation = (distribution.ROOT / 'docs/distribution.md').read_text(encoding='utf-8')
        self.assertIn('`distribution/windows-ubuntu`ブランチへのpushで自動起動', documentation)
        self.assertIn('手動の`workflow_dispatch`も保持', documentation)
        self.assertIn('他のブランチへのpush、タグ、pull requestでは自動起動しない', documentation)


if __name__ == '__main__':
    started = time.monotonic()
    suite = (unittest.defaultTestLoader.loadTestsFromNames(sys.argv[1:], module=sys.modules[__name__]) if len(sys.argv) > 1 else
             unittest.defaultTestLoader.loadTestsFromTestCase(DistributionTests))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print(f'ELAPSED: {time.monotonic() - started:.3f}s')
    print('対象外: 実Actions・実Windows/WSL2・実機での音声聴取・外部API・通話・独立プライバシー審査の代替')
    sys.exit(not result.wasSuccessful())

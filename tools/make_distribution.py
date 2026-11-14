#!/usr/bin/env python3
"""Create a reviewed, source-only Windows/WSL or Ubuntu distribution."""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import stat
import subprocess
import tarfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]

# Exact paths, not directory globs. The existing windows-poc.md and the large
# regression suites are deliberately absent: some contain historical details.
SOURCE_FILES = (
    'docs/distribution.md', 'src/main.rs',
    'web/app.js', 'web/audio-worklet.js', 'web/index.html', 'web/style.css',
    'fixtures/greeting.wav', 'fixtures/speech/caller.wav', 'fixtures/speech/manifest.json',
    'fixtures/speech/operator.wav', 'fixtures/speech/prompt.wav',
    'tools/api_budget.py', 'tools/api_setup.py', 'tools/asterisk_ami.py', 'tools/budget_transfer.py',
    'tools/check_poc.py', 'tools/desktop_dots.py', 'tools/desktop_dots_trial.py',
    'tools/dots_nonbilling_probe.py', 'tools/external_audio.py', 'tools/external_pcm_bridge.py',
    'tools/incoming_trial.py', 'tools/live_transport.py', 'tools/live_trial.py', 'tools/local_caller.py',
    'tools/media_diagnostics.py', 'tools/mobile_adapter.py', 'tools/mobile_profile.py',
    'tools/plan_browser_trial.py', 'tools/poc_server.py', 'tools/private_store.py',
    'tools/probe_readiness.py', 'tools/reception_history.py', 'tools/setup_mobile.py',
    'tools/setup_poc.sh', 'tools/sip_registration.py', 'tools/speech_media.py',
    'tools/start_wsl_poc.sh', 'tools/trial_media.py', 'tools/voice_ai.py',
)

# No release approval is implied by the allowlist. Several sources contain
# historical observations; some are part of the paid-admission fingerprint or
# reception behavior. Until those are safely separated and the *entire*
# allowlist is reviewed, do not populate this map. The CLI cannot override it.
# Each value must be the SHA-256 of its reviewed blob at the intended revision.
REVIEWED_SHA256 = {}


def reviewed_sources(sources, approved):
    if not sources or len(set(sources)) != len(sources) or set(approved) != set(sources):
        raise ValueError('distribution blocked: complete source privacy review is required')
    for name in sources:
        if (not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*', name)
                or any(part in ('.', '..') for part in name.split('/'))
                or not re.fullmatch(r'[0-9a-f]{64}', approved[name])):
            raise ValueError('invalid reviewed source manifest')


def git_sources(root, revision, sources, approved):
    """Read only named regular blobs at a full commit, never the worktree."""
    reviewed_sources(sources, approved)
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('revision must be a full lowercase commit SHA-1')
    head = subprocess.run(['git', '-C', str(root), 'rev-parse', '--verify', 'HEAD^{commit}'],
                          check=True, stdout=subprocess.PIPE).stdout.decode('ascii').strip()
    if head != revision:
        raise ValueError('revision does not match the checked-out commit')
    tree = subprocess.run(['git', '-C', str(root), 'ls-tree', '-r', '-z', revision, '--', *sources],
                          check=True, stdout=subprocess.PIPE).stdout
    blobs = {}
    for entry in tree.split(b'\0'):
        if not entry:
            continue
        header, path = entry.split(b'\t', 1)
        mode, kind, object_id = header.split(b' ')
        name = path.decode('utf-8')
        if (name not in sources or name in blobs or mode not in (b'100644', b'100755')
                or kind != b'blob' or not re.fullmatch(b'[0-9a-f]{40}', object_id)):
            raise ValueError('unexpected or non-regular source in commit')
        blobs[name] = object_id
    if set(blobs) != set(sources):
        raise ValueError('reviewed source missing from commit')
    request = b''.join(blobs[name] + b'\n' for name in sources)
    data = subprocess.run(['git', '-C', str(root), 'cat-file', '--batch'], input=request,
                          check=True, stdout=subprocess.PIPE).stdout
    stream = io.BytesIO(data)
    result = {}
    for name in sources:
        header = stream.readline().rstrip(b'\n').split(b' ')
        if (len(header) != 3 or header[0] != blobs[name] or header[1] != b'blob'
                or not header[2].isdigit()):
            raise ValueError('invalid Git blob response')
        content = stream.read(int(header[2]))
        if len(content) != int(header[2]) or stream.read(1) != b'\n':
            raise ValueError('truncated Git blob response')
        if hashlib.sha256(content).hexdigest() != approved[name]:
            raise ValueError('source differs from privacy-reviewed content: ' + name)
        result[name] = content
    if stream.read(1):
        raise ValueError('unexpected trailing Git blob response')
    return result


def write_bundle(output, target, revision, contents):
    if target not in ('windows', 'ubuntu') or not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('invalid target or revision')
    if not contents or 'DISTRIBUTION.json' in contents:
        raise ValueError('invalid bundle contents')
    # Also validate paths for callers other than the CLI.
    for name in contents:
        if (not re.fullmatch(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*', name)
                or any(part in ('.', '..') for part in name.split('/'))):
            raise ValueError('invalid bundle path')
    metadata = {'format': 'denwamate-source-bundle-v1', 'target': target,
                'source_commit': revision,
                'files': {name: hashlib.sha256(data).hexdigest() for name, data in sorted(contents.items())}}
    entries = {**contents, 'DISTRIBUTION.json': (json.dumps(metadata, indent=2, sort_keys=True) + '\n').encode()}
    # Exclusive creation avoids overwriting existing output, including symlinks.
    # A write failure may leave an incomplete new file; it is never uploaded by
    # the workflow, and must not be mistaken for a successful bundle.
    with output.open('xb') as raw:
        if target == 'windows':
            with zipfile.ZipFile(raw, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
                for name, data in sorted(entries.items()):
                    item = zipfile.ZipInfo('DenwaMate/' + name, (1980, 1, 1, 0, 0, 0))
                    item.compress_type = zipfile.ZIP_DEFLATED
                    item.external_attr = (stat.S_IFREG | (0o755 if name.endswith('.sh') else 0o644)) << 16
                    archive.writestr(item, data)
        else:
            with gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as compressed:
                with tarfile.open(fileobj=compressed, mode='w') as archive:
                    for name, data in sorted(entries.items()):
                        item = tarfile.TarInfo('DenwaMate/' + name)
                        item.size, item.mtime = len(data), 0
                        item.mode = 0o755 if name.endswith('.sh') else 0o644
                        archive.addfile(item, io.BytesIO(data))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', choices=('windows', 'ubuntu'))
    parser.add_argument('output', type=Path, help='new archive path; an existing file is never replaced')
    parser.add_argument('--revision', help='full SHA-1 of the checked-out commit (default: HEAD)')
    args = parser.parse_args(argv)
    reviewed_sources(SOURCE_FILES, REVIEWED_SHA256)
    revision = args.revision or subprocess.run(
        ['git', '-C', str(ROOT), 'rev-parse', '--verify', 'HEAD^{commit}'],
        check=True, stdout=subprocess.PIPE).stdout.decode('ascii').strip()
    contents = git_sources(ROOT, revision, SOURCE_FILES, REVIEWED_SHA256)
    write_bundle(args.output, args.target, revision, contents)
    print(f'Source-only {args.target} bundle: {args.output} ({revision}; {len(contents)} files)')


if __name__ == '__main__':
    main()

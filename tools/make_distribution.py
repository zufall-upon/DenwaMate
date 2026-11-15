#!/usr/bin/env python3
"""Create a reviewed Windows/WSL or Ubuntu installable distribution."""
import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]

# Exact application paths, not directory globs. Personal desktop operator aids,
# development check suites and historical documentation are not application
# dependencies and are deliberately absent.
SOURCE_FILES = (
    'install.sh', 'start.sh', 'uninstall.sh',
    'Install.ps1', 'Start.ps1', 'Uninstall.ps1', 'Windows.ps1',
    'tools/installer.py', 'tools/installer_deps.py',
    'docs/distribution.md', 'src/main.rs',
    'web/app.js', 'web/audio-worklet.js', 'web/index.html', 'web/style.css',
    'fixtures/greeting.wav', 'fixtures/speech/caller.wav', 'fixtures/speech/manifest.json',
    'fixtures/speech/operator.wav', 'fixtures/speech/prompt.wav',
    'tools/api_budget.py', 'tools/api_setup.py', 'tools/asterisk_ami.py', 'tools/budget_transfer.py',
    'tools/budget_baseline.py', 'tools/migrate_budget_baseline.py', 'tools/poc_runtime.py',
    'tools/external_audio.py', 'tools/external_pcm_bridge.py',
    'tools/incoming_trial.py', 'tools/live_transport.py', 'tools/live_trial.py', 'tools/local_caller.py',
    'tools/media_diagnostics.py', 'tools/mobile_adapter.py', 'tools/mobile_profile.py',
    'tools/plan_browser_trial.py', 'tools/poc_server.py', 'tools/private_store.py',
    'tools/probe_readiness.py', 'tools/reception_history.py', 'tools/setup_mobile.py',
    'tools/setup_poc.sh', 'tools/sip_registration.py', 'tools/speech_media.py',
    'tools/start_wsl_poc.sh', 'tools/trial_media.py', 'tools/voice_ai.py',
)

# No release approval is implied by the allowlist. This map records the
# individually inspected, distribution-safe application blobs. It must be
# reviewed again when any included content changes. The CLI cannot override it.
# Each value must be the SHA-256 of its reviewed blob at the intended revision.
REVIEWED_SHA256 = {
    'install.sh': '314e57bab81b71abf23ca13d53cb6c6ee31d9454891d6332f6d6c0ba1aafca3b',
    'start.sh': '63766c373161b58c6fa2cb4dda1c4feb46d8bfb7ff2a3330261c66f72e91dc68',
    'uninstall.sh': '00bdbcac934957c311c8e8eef5bda1adcf3fa88aba6a59ed1ef425db01183298',
    'Install.ps1': '7e65ab9816ab4c20a7db173067620ef936d7f49b873225486abf3559d03fcbe6',
    'Start.ps1': '604e2a42554702b49afe57ddff5d955fac0e8fbe5d29c8a676181fc8770e6137',
    'Uninstall.ps1': 'eda3d2e21845212a22de41bfe4ffd124410f3da4b737ece37034750cf948e0ce',
    'Windows.ps1': '23dc96bf17a5b938e05611c8e9b6dfbbd48be0e2ec1f0c5735cfa867ed70f4a4',
    'tools/installer.py': 'f65d878a5afba10655f8a616fa9629900a01ec3a4b2ec6700e028a89f453cacc',
    'tools/installer_deps.py': 'f1402b673ae67f1e74533dd8debf2d4b43dabd7bc49130b3d971b5b742b5ef6c',
    'docs/distribution.md': '6db9ad527f65d64b78325760f507154f8c5b77a9a25264c9b301cefd114ce914',
    'src/main.rs': 'c12c31531df3d605c087e2aad159651067d0a62a708f2f1e4bc410dd5d06ee92',
    'web/app.js': 'f621a2750d0dc4887634eba7812685da19d9e5a044e892f02c0405d8dd321ee8',
    'web/audio-worklet.js': 'f05e2c16a152940c23b857754a9eaf43cc8342b9f92af2261a1a63e2bf3eeafb',
    'web/index.html': 'dfae8b33d9b25d595816988209742ece0ccd7c9db297066ad6fdb548f9db2b26',
    'web/style.css': '11b631d0e6b8e98625e1d833bed3bdc8fb1198ee21f614b9e4232f40e622c583',
    'fixtures/greeting.wav': '088413610fab93e2ea3f8110ef2925d20c00e3bf07c5892144af172b783f164d',
    'fixtures/speech/caller.wav': '95b5c0a5dac961ccd4425b4dff51a4ea1e151a735acaaab820841264fdb01872',
    'fixtures/speech/manifest.json': 'fb4337c49c882bc86ac16adc503c091a2fe936be909aecf84e93e8e7daf0a328',
    'fixtures/speech/operator.wav': 'ce04475c3f5c04dd3649f3363800895a19c5b713c0293b900811f212526de90d',
    'fixtures/speech/prompt.wav': '0e179d6f3f1a640ef6d33802a81f82a0248e09b4806318f66d63a29eafdb2e78',
    'tools/api_budget.py': '950c020aa927dff991e8e50250e0e622e298565834e0cd421d4c0283ff82417d',
    'tools/api_setup.py': '6a9c8390f03912be70b89b1487ea75dd56f438bf11c3e5372ddfbd65f64cac36',
    'tools/asterisk_ami.py': 'e99875a2d5d71563b71c8b6a2b9aaed9a5d34e9213b85dc6db70b2440b1baddf',
    'tools/budget_transfer.py': 'c9a662e2a1dfb7da674094ad502d3a9e9e7198019e3c3ce4552d40d42e24d4a1',
    'tools/budget_baseline.py': 'c47816c0058fdc07b1028786449f910cbb739c5260cab5a23e0fd055bc612ef1',
    'tools/migrate_budget_baseline.py': '0abf599b6a8c3fdef3ec169c630a63558010cd081f98dea614a83ad2f96b2c04',
    'tools/poc_runtime.py': '0ba06bca11ef317c371118324241abc4c465bded8c8094ce5ee8862544b95e65',
    'tools/external_audio.py': 'b346681d60cc768ec51ed470fc11ea463a32f1423dedbf0cb8f3feaf2b507d69',
    'tools/external_pcm_bridge.py': 'f1e8579bb6ddd6221339433c7a8ea182c32fafc8fdce2b5284ed49603839eb1a',
    'tools/incoming_trial.py': '8f96af3dd194100047329f9d2151d686b7f4500e701058cdc23be269396dd0a4',
    'tools/live_transport.py': '59803d5ed89888e735b1fab256d35e34496b8c5cd0bd21904f78bd1eba12407e',
    'tools/live_trial.py': '21fc13e1f1dd5f2e38bfab845d9f1bcd047aab44e9ae47524d1a3e27ec3a6d18',
    'tools/local_caller.py': '2986450fb0d8bb41117b75c70d2c6ae409458748cc18f49832fdbbf6e176fe43',
    'tools/media_diagnostics.py': '9c68ebda054d8646a950c18d4e1849743154b500ac8be013f3c2ea7900f93089',
    'tools/mobile_adapter.py': 'aef6500caba3efe9b006960fabd12d78441bd0ef98e17be460085f4ff8371fd8',
    'tools/mobile_profile.py': '8003eb53fe8f8a398d9107a29f37b4246b3376e60f5a128b50c7b75b7e91c3b2',
    'tools/plan_browser_trial.py': '32d59b0a1499212e3cb8e841b69b2ec7af66641580d62fb3ec291678b0c8485d',
    'tools/poc_server.py': '633b6a995495d1c0e378eba1bb18dc2c1bec0141fb2f8a155db0505f0450ab46',
    'tools/private_store.py': '540dd08337f5f296e882942528bf1f4aad0e599a27291602879d89cbf033ea86',
    'tools/probe_readiness.py': '1657c4cb69a384a6de8f43e792ea69bec8be0dc06d01274550ddafa70bfa2613',
    'tools/reception_history.py': '7084ab3e168b08e3205eb969b0de8520fccb13350f51ae42cfccb3c8b1bfbca3',
    'tools/setup_mobile.py': 'cb13f0ef2fde1604bd3d6ab80d98b4ef2d15f4fa49db890edd595ab7a9b264fd',
    'tools/setup_poc.sh': '6d5f80469cfbb7b6427315c42b8f926f1c183e3f50810c4530738982b33b3d94',
    'tools/sip_registration.py': '4f7ada9c24d5183f99011407be002370f66b019981c3c5a31170a48ba176c8cf',
    'tools/speech_media.py': '9cb145297696ddd51c37e3009fb17c2fa028679d17394f11a5f511b3bea72a16',
    'tools/start_wsl_poc.sh': '57511bf5ac868d5e18dc1628c69bca08c728ce08743de44e00957e5d6c9d2aa0',
    'tools/trial_media.py': 'e4f29c0292d186718a59477628ed5f52932af6c6a5bb494bd9577290831cdf98',
    'tools/voice_ai.py': 'b53aeda240edbf9f703dd9782f3707cd4054d43ec73d194be0c6f1132b084b13',
}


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


def build_bridge(contents, revision):
    """Compile the reviewed Git blob on the supported build OS, not the worktree."""
    import installer_deps
    installer_deps.check_os(False)
    if platform.machine() != 'x86_64':
        raise ValueError('bridge build requires Ubuntu 26.04 amd64')
    selected = os.environ.get('DENWAMATE_BUILD_RUSTC')
    candidates = ([Path(selected)] if selected else
                  [Path('/usr/lib/rust-1.93/bin/rustc'),
                   Path.home() / '_temp/DenwaMate/.sortie-env/runtime/usr/lib/rust-1.93/bin/rustc'])
    compiler = next((path for path in candidates if path.is_file()), None)
    linker = shutil.which('cc')
    if compiler is None or not compiler.is_absolute() or linker is None or not shutil.which('readelf'):
        raise ValueError('bridge build requires Rust 1.93.1, cc and readelf on Ubuntu 26.04')
    env = {key: value for key, value in os.environ.items()
           if key not in ('LD_PRELOAD', 'LD_AUDIT', 'RUSTFLAGS', 'RUSTC_WRAPPER', 'CC', 'CFLAGS', 'LDFLAGS')}
    env['LC_ALL'] = 'C'
    private_lib = (compiler.parents[4] / 'usr/lib/x86_64-linux-gnu'
                   if compiler.parts[-5:] == ('usr', 'lib', 'rust-1.93', 'bin', 'rustc') else None)
    if private_lib and private_lib.is_dir() and compiler != Path('/usr/lib/rust-1.93/bin/rustc'):
        env['LD_LIBRARY_PATH'] = str(private_lib)
    else:
        env.pop('LD_LIBRARY_PATH', None)
    rustc = subprocess.check_output([str(compiler), '--version', '--verbose'], env=env, text=True, timeout=30).strip()
    if not rustc.startswith('rustc 1.93.1 ') or 'host: x86_64-unknown-linux-gnu' not in rustc:
        raise ValueError('bridge build requires the x86_64 Rust 1.93.1 toolchain')
    sysroot = Path(subprocess.check_output([str(compiler), '--print', 'sysroot'], env=env,
                                          text=True, timeout=30).strip())
    stdlibs = list((sysroot / 'lib/rustlib/x86_64-unknown-linux-gnu/lib').glob('libstd-*.rlib'))
    if len(stdlibs) != 1:
        raise ValueError('bridge build requires exactly one Rust target standard library')
    linker_version = subprocess.check_output([linker, '--version'], env=env, text=True, timeout=30).splitlines()[0]
    libc_version = subprocess.check_output(['ldd', '--version'], env=env, text=True, timeout=30).splitlines()[0]
    flags = ['--edition=2021', '--crate-name', 'denwamate_bridge', '--target=x86_64-unknown-linux-gnu',
             '-C', 'opt-level=2', '-C', 'debuginfo=0', '-C', 'strip=symbols', '-C', 'linker=' + linker]
    with tempfile.TemporaryDirectory(prefix='denwamate-bridge-build-') as temporary:
        stage = Path(temporary)
        (stage / 'main.rs').write_bytes(contents['src/main.rs'])
        binary_path = stage / 'bridge'
        args = [str(compiler), *flags, '--remap-path-prefix', temporary + '=/source',
                str(stage / 'main.rs'), '-o', str(binary_path)]
        subprocess.run(args, env=env, check=True, timeout=120)
        binary = binary_path.read_bytes()
        inspection = subprocess.check_output(['readelf', '-h', '-l', '-d', '-V', str(binary_path)],
                                             env=env, text=True, timeout=30)
        needed = sorted(re.findall(r'\(NEEDED\).*\[(.*?)\]', inspection))
        versions = re.findall(r'Name: GLIBC_([0-9.]+)', inspection)
        if ('Class:                             ELF64' not in inspection or
                'Machine:                           Advanced Micro Devices X86-64' not in inspection or
                '[Requesting program interpreter: /lib64/ld-linux-x86-64.so.2]' not in inspection or
                needed != ['ld-linux-x86-64.so.2', 'libc.so.6', 'libgcc_s.so.1'] or
                not versions or any(tuple(map(int, version.split('.'))) > (2, 43) for version in versions)):
            raise ValueError('bridge ELF ABI or required shared libraries are unsupported')
        clean_env = {key: value for key, value in env.items() if key != 'LD_LIBRARY_PATH'}
        ldd = subprocess.run(['ldd', str(binary_path)], env=clean_env, capture_output=True, text=True, timeout=15)
        found = sorted(re.findall(r'^\s*(\S+)\s+=>\s+/', ldd.stdout, re.MULTILINE))
        if ldd.returncode or 'not found' in ldd.stdout or found != ['libc.so.6', 'libgcc_s.so.1']:
            raise ValueError('bridge build has missing or unexpected shared libraries: ' + ldd.stdout + ldd.stderr)
        probe = subprocess.run([str(binary_path)], env=clean_env, capture_output=True, text=True, timeout=15)
        if probe.returncode != 1 or 'bridge error: expected AUDIO_PORT' not in probe.stderr:
            raise ValueError('bridge executable compatibility probe failed')
    record = {'format': 'denwamate-bridge-build-v1', 'source_commit': revision,
              'source_sha256': hashlib.sha256(contents['src/main.rs']).hexdigest(),
              'binary_sha256': hashlib.sha256(binary).hexdigest(), 'target': 'x86_64-unknown-linux-gnu',
              'build_os': 'ubuntu-26.04-amd64', 'rustc': rustc, 'linker': linker_version,
              'rustc_sha256': hashlib.sha256(compiler.read_bytes()).hexdigest(),
              'rust_std_sha256': hashlib.sha256(stdlibs[0].read_bytes()).hexdigest(),
              'linker_sha256': hashlib.sha256(Path(linker).read_bytes()).hexdigest(),
              'libc': libc_version, 'command': ['rustc', *flags, '--remap-path-prefix',
                                               '<build-dir>=/source', '/source/main.rs', '-o', 'bridge'],
              'interpreter': '/lib64/ld-linux-x86-64.so.2', 'needed': found,
              'glibc_versions': sorted(set(versions), key=lambda value: tuple(map(int, value.split('.'))))}
    return {'libexec/bridge': binary, 'BRIDGE-BUILD.json': (json.dumps(record, indent=2, sort_keys=True) + '\n').encode()}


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
    metadata = {'format': 'denwamate-installer-bundle-v1', 'target': target,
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
                    item.external_attr = (stat.S_IFREG | (0o755 if name.endswith('.sh') or name == 'libexec/bridge' else 0o644)) << 16
                    archive.writestr(item, data)
        else:
            with gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as compressed:
                with tarfile.open(fileobj=compressed, mode='w') as archive:
                    for name, data in sorted(entries.items()):
                        item = tarfile.TarInfo('DenwaMate/' + name)
                        item.size, item.mtime = len(data), 0
                        item.mode = 0o755 if name.endswith('.sh') or name == 'libexec/bridge' else 0o644
                        archive.addfile(item, io.BytesIO(data))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('target', choices=('windows', 'ubuntu'))
    parser.add_argument('output', type=Path, help='new archive path; an existing file is never replaced')
    parser.add_argument('--revision', help='full SHA-1 of the checked-out commit (default: HEAD)')
    parser.add_argument('--also-windows', type=Path, help='write a Windows bundle from the same bridge build (with ubuntu target)')
    args = parser.parse_args(argv)
    reviewed_sources(SOURCE_FILES, REVIEWED_SHA256)
    revision = args.revision or subprocess.run(
        ['git', '-C', str(ROOT), 'rev-parse', '--verify', 'HEAD^{commit}'],
        check=True, stdout=subprocess.PIPE).stdout.decode('ascii').strip()
    contents = git_sources(ROOT, revision, SOURCE_FILES, REVIEWED_SHA256)
    if args.also_windows and args.target != 'ubuntu':
        parser.error('--also-windows requires the ubuntu target')
    contents.update(build_bridge(contents, revision))
    write_bundle(args.output, args.target, revision, contents)
    if args.also_windows:
        write_bundle(args.also_windows, 'windows', revision, contents)
    print(f'Installable {args.target} bundle: {args.output} ({revision}; {len(contents)} files)')


if __name__ == '__main__':
    main()

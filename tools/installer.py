#!/usr/bin/env python3
"""Install and remove only a recorded, unchanged DenwaMate version."""
import hashlib
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
import installer_deps as deps

NAME = re.compile(r'[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\Z')
SHA = re.compile(r'[0-9a-f]{64}\Z')
REVISION = re.compile(r'[0-9a-f]{40}\Z')


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def valid_name(name):
    return (isinstance(name, str) and NAME.fullmatch(name) is not None and
            all(part not in ('.', '..') for part in name.split('/')))


def identity(path):
    info = path.stat(follow_symlinks=False)
    return [info.st_dev, info.st_ino]


def read_regular(path):
    deps.no_symlink(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as file:
        require(stat.S_ISREG(os.fstat(file.fileno()).st_mode), 'Not a regular file: ' + str(path))
        return file.read()


def bundle(source):
    raw = read_regular(source / 'DISTRIBUTION.json')
    data = json.loads(raw)
    require(isinstance(data, dict) and REVISION.fullmatch(data.get('source_commit', '')) is not None,
            'Invalid distribution revision')
    require(data.get('target') in ('windows', 'ubuntu'), 'Invalid distribution target')
    files = data.get('files')
    require(isinstance(files, dict) and files and 'DISTRIBUTION.json' not in files,
            'Invalid distribution file list')
    for name, value in files.items():
        require(valid_name(name) and isinstance(value, str) and SHA.fullmatch(value), 'Invalid distribution path or hash')
    return data, raw


def verify_source(source, data):
    for name, expected in data['files'].items():
        require(digest(read_regular(source / name)) == expected, 'Distribution file changed: ' + name)
    verify_bridge(source, data)


def verify_bridge(source, data, *, probe=False):
    """Bind the packaged ELF to its build record and check the host loader."""
    files = data['files']
    name, build_name = 'libexec/bridge', 'BRIDGE-BUILD.json'
    require(all(item in files for item in (name, build_name, 'src/main.rs')), 'Packaged bridge or build record missing')
    build_raw = read_regular(source / build_name)
    binary = read_regular(source / name)
    require(digest(build_raw) == files[build_name] and digest(binary) == files[name], 'Packaged bridge changed')
    build = json.loads(build_raw)
    require(build.get('format') == 'denwamate-bridge-build-v1' and
            build.get('source_commit') == data['source_commit'] and
            build.get('source_sha256') == files['src/main.rs'] and
            build.get('binary_sha256') == files[name] and
            build.get('target') == 'x86_64-unknown-linux-gnu' and
            build.get('build_os') == 'ubuntu-26.04-amd64' and
            build.get('needed') == ['libc.so.6', 'libgcc_s.so.1'] and
            build.get('interpreter') == '/lib64/ld-linux-x86-64.so.2' and
            isinstance(build.get('rustc'), str) and build['rustc'].startswith('rustc 1.93.1 ') and
            isinstance(build.get('linker'), str) and build['linker'] and
            all(isinstance(build.get(key), str) and SHA.fullmatch(build[key]) for key in
                ('rustc_sha256', 'rust_std_sha256', 'linker_sha256')) and
            isinstance(build.get('command'), list) and build['command'], 'Invalid bridge build record')
    require(len(binary) > 64 and binary[:6] == b'\x7fELF\x02\x01' and
            struct.unpack_from('<H', binary, 18)[0] == 62, 'Bridge is not a little-endian x86-64 ELF')
    env = {key: value for key, value in os.environ.items() if key not in ('LD_LIBRARY_PATH', 'LD_PRELOAD', 'LD_AUDIT')}
    env['LC_ALL'] = 'C'
    result = subprocess.run(['ldd', str(source / name)], env=env, capture_output=True, text=True, timeout=15)
    found = sorted(re.findall(r'^\s*(\S+)\s+=>\s+/', result.stdout, re.MULTILINE))
    require(result.returncode == 0 and 'not found' not in result.stdout and found == build['needed'] and
            build['interpreter'] in result.stdout, 'Bridge shared libraries or ABI are unavailable: ' + result.stdout + result.stderr)
    if probe:
        result = subprocess.run([str(source / name)], env=env, capture_output=True, text=True, timeout=15)
        require(result.returncode == 1 and 'bridge error: expected AUDIO_PORT' in result.stderr,
                'Bridge executable failed its compatibility probe')


def paths(revision):
    home = Path.home()
    root = Path(os.environ.get('DENWAMATE_INSTALL_ROOT', str(home / '.local/share/DenwaMate')))
    private = Path(os.environ.get('DENWAMATE_PRIVATE', str(home / '_temp/DenwaMate')))
    deps.no_symlink(root)
    deps.no_symlink(private)
    require(root != private and root not in private.parents and private not in root.parents,
            'Installation and private data directories must be separate')
    return root, private, root / 'versions' / revision, root / 'receipts' / (revision + '.json')


def save_receipt(path, receipt):
    content = (json.dumps(receipt, sort_keys=True, indent=2) + '\n').encode()
    fd, temp = tempfile.mkstemp(prefix='.receipt-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def load_receipt(path, data, raw, version):
    receipt = json.loads(read_regular(path))
    require(isinstance(receipt, dict) and receipt.get('format') == 1 and
            receipt.get('revision') == data['source_commit'] and
            receipt.get('manifest_sha256') == digest(raw), 'Ownership record does not match this package')
    expected = {**data['files'], 'DISTRIBUTION.json': digest(raw)}
    files, directories = receipt.get('files'), receipt.get('directories')
    require(isinstance(files, dict) and isinstance(directories, dict) and '' in directories,
            'Invalid ownership record')
    for name, entry in files.items():
        require(valid_name(name) and name in expected and isinstance(entry, dict) and
                entry.get('sha256') == expected[name] and valid_identity(entry.get('identity')),
                'Invalid owned file record')
    for name, entry in directories.items():
        require((name == '' or valid_name(name)) and valid_identity(entry), 'Invalid owned directory record')
        if name:
            require(any(item.startswith(name + '/') for item in expected), 'Unexpected owned directory')
    require(not version.is_symlink() and version.is_dir() and identity(version) == directories[''],
            'Installation directory was replaced; nothing removed')
    return receipt


def valid_identity(value):
    return isinstance(value, list) and len(value) == 2 and all(isinstance(x, int) and x >= 0 for x in value)


def acquire_lock(root, revision, *, exclusive, create=False):
    directory = root / 'locks'
    deps.no_symlink(directory)
    require(directory.is_dir(), 'Installation lock directory is missing')
    path = directory / (revision + '.lock')
    flags = os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT if create else 0)
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1 and info.st_size == 0,
                'Unsafe installation lock')
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('This version is running or being changed; nothing removed')
        return fd, [info.st_dev, info.st_ino]
    except BaseException:
        os.close(fd)
        raise


def verify_owned(version, receipt, *, allow_missing=False):
    """Reject replacements, links and unknown content before changing anything."""
    dirs, files = receipt['directories'], receipt['files']
    for name, expected in dirs.items():
        path = version / name
        if not path.exists() and not path.is_symlink() and allow_missing:
            continue
        deps.no_symlink(path)
        require(path.is_dir() and identity(path) == expected, 'Owned directory was replaced: ' + name)
    for current, names, names_files in os.walk(version, followlinks=False):
        directory = Path(current)
        for name in names + names_files:
            path = directory / name
            relative = path.relative_to(version).as_posix()
            require(not path.is_symlink(), 'Symlink in installation; nothing removed: ' + relative)
            require(relative in dirs if path.is_dir() else relative in files,
                    'Unrecorded installation content; nothing removed: ' + relative)
    for name, entry in files.items():
        path = version / name
        if not path.exists() and not path.is_symlink() and allow_missing:
            continue
        require(identity(path) == entry['identity'] and digest(read_regular(path)) == entry['sha256'],
                'Owned file was replaced or changed; nothing removed: ' + name)


def make_directory(version, name, receipt, receipt_path):
    if name in receipt['directories']:
        return
    parent = str(Path(name).parent)
    parent = '' if parent == '.' else parent
    require(parent in receipt['directories'], 'Parent directory is not recorded')
    path = version / name
    path.mkdir(mode=0o700)
    receipt['directories'][name] = identity(path)
    save_receipt(receipt_path, receipt)


def install(source, data, raw):
    verify_source(source, data)
    root, private, version, receipt_path = paths(data['source_commit'])
    deps.check_os(os.environ.get('DENWAMATE_REQUIRE_WSL2') == '1')
    deps.private_dir(private)
    python, pythonpath = deps.prepare_python(private)
    runtime = deps.prepare_runtime(private)
    deps.private_dir(root)
    deps.private_dir(root / 'versions')
    deps.private_dir(root / 'receipts')
    deps.private_dir(root / 'locks')
    lockfd, lock_identity = acquire_lock(root, data['source_commit'], exclusive=True, create=True)
    try:
        install_locked(source, data, raw, private, python, pythonpath, runtime, version, receipt_path, lock_identity)
    finally:
        os.close(lockfd)


def install_locked(source, data, raw, private, python, pythonpath, runtime, version, receipt_path, lock_identity):
    if version.exists() or version.is_symlink() or receipt_path.exists() or receipt_path.is_symlink():
        receipt = load_receipt(receipt_path, data, raw, version)
        verify_owned(version, receipt, allow_missing=True)
        require(receipt.get('private') == str(private) and receipt.get('runtime') == str(runtime) and
                receipt.get('python') == str(python) and receipt.get('pythonpath') == (str(pythonpath) if pythonpath else None) and
                receipt.get('lock_identity') == lock_identity,
                'Existing installation uses different private dependencies; left unchanged')
    else:
        version.mkdir(mode=0o700)
        receipt = {'format': 1, 'revision': data['source_commit'], 'manifest_sha256': digest(raw),
                   'private': str(private), 'runtime': str(runtime), 'python': str(python),
                   'pythonpath': str(pythonpath) if pythonpath else None,
                   'lock_identity': lock_identity,
                   'directories': {'': identity(version)}, 'files': {}, 'complete': False}
        save_receipt(receipt_path, receipt)
    content = {name: read_regular(source / name) for name in data['files']}
    content['DISTRIBUTION.json'] = raw
    for name, contents in sorted(content.items()):
        parts = name.split('/')
        for i in range(1, len(parts)):
            make_directory(version, '/'.join(parts[:i]), receipt, receipt_path)
        path = version / name
        if name in receipt['files']:
            require(path.exists() and identity(path) == receipt['files'][name]['identity'] and
                    digest(read_regular(path)) == digest(contents), 'Recorded file missing or changed: ' + name)
            continue
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o700 if name.endswith('.sh') or name == 'libexec/bridge' else 0o600)
        with os.fdopen(fd, 'wb') as file:
            file.write(contents)
            file.flush()
            os.fsync(file.fileno())
        receipt['files'][name] = {'identity': identity(path), 'sha256': digest(contents)}
        save_receipt(receipt_path, receipt)
    verify_bridge(version, data, probe=True)
    receipt['complete'] = True
    save_receipt(receipt_path, receipt)
    print('Installed: ' + str(version))
    print('Start with: sh ' + str(version / 'start.sh'))
    print('Uninstall with: sh ' + str(version / 'uninstall.sh'))


def start(data, raw):
    root, _, version, receipt_path = paths(data['source_commit'])
    receipt = load_receipt(receipt_path, data, raw, version)
    lockfd, lock_identity = acquire_lock(root, data['source_commit'], exclusive=False)
    try:
        start_locked(data, receipt, version, lockfd, lock_identity)
    finally:
        os.close(lockfd)


def start_locked(data, receipt, version, lockfd, lock_identity):
    require(receipt.get('lock_identity') == lock_identity, 'Installation lock was replaced')
    require(receipt.get('complete') is True and set(receipt['files']) == {*data['files'], 'DISTRIBUTION.json'},
            'Installation is incomplete')
    verify_owned(version, receipt)
    deps.check_os(os.environ.get('DENWAMATE_REQUIRE_WSL2') == '1')
    private, runtime, python = (Path(receipt[key]) for key in ('private', 'runtime', 'python'))
    deps.no_symlink(private)
    require(private.is_dir() and private.stat().st_uid == os.getuid() and not private.stat().st_mode & 0o077,
            'Recorded private data directory is missing or unsafe; left unchanged')
    verify_bridge(version, data, probe=True)
    require(deps.runtime_ok(runtime), 'Installed runtime is no longer compatible; left unchanged')
    env = {**os.environ, 'DENWAMATE_PRIVATE': str(private), 'DENWAMATE_RUNTIME': str(runtime),
           'DENWAMATE_REQUIRE_PRIOR_BUDGET': '1', 'PYTHONDONTWRITEBYTECODE': '1',
           'DENWAMATE_INSTALLED_MANIFEST_SHA256': receipt['manifest_sha256']}
    if receipt.get('pythonpath'):
        deps.no_symlink(Path(receipt['pythonpath']))
        env['PYTHONPATH'] = receipt['pythonpath'] + (os.pathsep + env['PYTHONPATH'] if env.get('PYTHONPATH') else '')
    require(deps.python_status(python, env)[0] == 0, 'Installed Python dependencies are no longer compatible')
    port = env.get('DENWAMATE_PORT', '8765')
    require(port.isdecimal() and 1 <= int(port) <= 65535, 'DENWAMATE_PORT must be a valid TCP port')
    os.set_inheritable(lockfd, True)
    os.execve(str(python), [str(python), str(version / 'tools/poc_server.py'), '--port', port], env)


def uninstall(data, raw):
    root, _, version, receipt_path = paths(data['source_commit'])
    if not receipt_path.exists() and not receipt_path.is_symlink() and not version.exists() and not version.is_symlink():
        print('This version is not installed; private data and dependencies were preserved.')
        return
    receipt = load_receipt(receipt_path, data, raw, version)
    lockfd, lock_identity = acquire_lock(root, data['source_commit'], exclusive=True)
    try:
        require(receipt.get('lock_identity') == lock_identity, 'Installation lock was replaced; nothing removed')
        uninstall_locked(version, receipt_path, receipt)
    finally:
        os.close(lockfd)


def uninstall_locked(version, receipt_path, receipt):
    verify_owned(version, receipt, allow_missing=True)
    # Directory descriptors and O_NOFOLLOW keep removal under the recorded tree.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    versionsfd = os.open(version.parent, flags)
    rootfd = None
    try:
        rootfd = os.open(version.name, flags, dir_fd=versionsfd)
        require(list((os.fstat(rootfd).st_dev, os.fstat(rootfd).st_ino)) == receipt['directories'][''],
                'Installation directory changed')
        for name, entry in sorted(receipt['files'].items(), reverse=True):
            parts = name.split('/')
            fd = os.dup(rootfd)
            try:
                prefix = []
                for component in parts[:-1]:
                    prefix.append(component)
                    try:
                        child = os.open(component, flags, dir_fd=fd)
                    except FileNotFoundError:
                        child = None
                    os.close(fd)
                    fd = child
                    if fd is None:
                        break
                    info = os.fstat(fd)
                    require([info.st_dev, info.st_ino] == receipt['directories']['/'.join(prefix)],
                            'Owned directory changed during removal')
                if fd is None:
                    continue
                try:
                    item = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
                except FileNotFoundError:
                    continue
                with os.fdopen(item, 'rb') as file:
                    info = os.fstat(file.fileno())
                    require(stat.S_ISREG(info.st_mode) and [info.st_dev, info.st_ino] == entry['identity'] and
                            digest(file.read()) == entry['sha256'], 'Owned file changed during removal')
                os.unlink(parts[-1], dir_fd=fd)
            finally:
                if fd is not None:
                    os.close(fd)
        for name in sorted((x for x in receipt['directories'] if x), key=lambda x: x.count('/'), reverse=True):
            parts = name.split('/')
            fd = os.dup(rootfd)
            try:
                prefix = []
                for component in parts[:-1]:
                    prefix.append(component)
                    try:
                        child = os.open(component, flags, dir_fd=fd)
                    except FileNotFoundError:
                        child = None
                    os.close(fd)
                    fd = child
                    if fd is None:
                        break
                    info = os.fstat(fd)
                    require([info.st_dev, info.st_ino] == receipt['directories']['/'.join(prefix)],
                            'Owned directory changed during removal')
                if fd is None:
                    continue
                try:
                    info = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                require(stat.S_ISDIR(info.st_mode) and [info.st_dev, info.st_ino] == receipt['directories'][name],
                        'Owned directory changed during removal')
                os.rmdir(parts[-1], dir_fd=fd)
            finally:
                if fd is not None:
                    os.close(fd)
        info = os.stat(version.name, dir_fd=versionsfd, follow_symlinks=False)
        require(stat.S_ISDIR(info.st_mode) and [info.st_dev, info.st_ino] == receipt['directories'][''],
                'Installation directory changed during removal')
        os.rmdir(version.name, dir_fd=versionsfd)
    finally:
        if rootfd is not None:
            os.close(rootfd)
        os.close(versionsfd)
    receipt_path.unlink()
    print('Removed this version only. Private data, shared dependencies and WSL were preserved.')


def main():
    require(len(sys.argv) == 3 and sys.argv[1] in ('install', 'start', 'uninstall'), 'Invalid installer invocation')
    source = Path(sys.argv[2])
    data, raw = bundle(source)
    if sys.argv[1] == 'install':
        install(source, data, raw)
    elif sys.argv[1] == 'start':
        start(data, raw)
    else:
        uninstall(data, raw)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, subprocess.SubprocessError) as error:
        print('DenwaMate: ' + str(error), file=sys.stderr)
        sys.exit(1)

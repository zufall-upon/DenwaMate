#!/usr/bin/env python3
"""Bounded, private dependency preparation for Ubuntu 26.04 amd64."""
import ctypes
import hashlib
import http.client
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile

PACKAGES = {
    'asterisk_1%3a22.5.2~dfsg+~cs6.15.60671435-1_amd64.deb': '5f3f1ba3c3f8557eb40cb136bfac735c33c3f6c8310b9008d9481f8b81561ce9',
    'asterisk-modules_1%3a22.5.2~dfsg+~cs6.15.60671435-1_amd64.deb': '1a6c64199fa5d87f411967cbf6410bd12f9236dd32d0e4e9729cba4cce1bf5fb',
}
APT_PACKAGES = (
    'asterisk=1:22.5.2~dfsg+~cs6.15.60671435-1',
    'asterisk-modules=1:22.5.2~dfsg+~cs6.15.60671435-1',
)
# Exact Ubuntu pool paths for the already-pinned packages. Downloads do not
# require local APT indexes or run update hooks against the host OS.
PACKAGE_PATHS = {
    APT_PACKAGES[0]: 'pool/universe/a/asterisk/asterisk_22.5.2~dfsg+~cs6.15.60671435-1_amd64.deb',
    APT_PACKAGES[1]: 'pool/universe/a/asterisk/asterisk-modules_22.5.2~dfsg+~cs6.15.60671435-1_amd64.deb',
    'liburiparser1=0.9.8+dfsg-2build1': 'pool/universe/u/uriparser/liburiparser1_0.9.8+dfsg-2build1_amd64.deb',
    'libxml2-16=2.15.2+dfsg-0.1ubuntu0.3': 'pool/main/libx/libxml2/libxml2-16_2.15.2+dfsg-0.1ubuntu0.3_amd64.deb',
    'libxslt1.1=1.1.45-0.1': 'pool/main/libx/libxslt/libxslt1.1_1.1.45-0.1_amd64.deb',
    'libjansson4=2.14-2build4': 'pool/main/j/jansson/libjansson4_2.14-2build4_amd64.deb',
    'libsqlite3-0=3.46.1-9ubuntu0.3': 'pool/main/s/sqlite3/libsqlite3-0_3.46.1-9ubuntu0.3_amd64.deb',
    'libedit2=3.1-20251016-1': 'pool/main/libe/libedit/libedit2_3.1-20251016-1_amd64.deb',
    'libffi8=3.5.2-4': 'pool/main/libf/libffi/libffi8_3.5.2-4_amd64.deb',
    'libbsd0=0.12.2-2build2': 'pool/main/libb/libbsd/libbsd0_0.12.2-2build2_amd64.deb',
    'libmd0=1.1.0-2build4': 'pool/main/libm/libmd/libmd0_1.1.0-2build4_amd64.deb',
    'libcap2=1:2.75-10ubuntu2': 'pool/main/libc/libcap2/libcap2_2.75-10ubuntu2_amd64.deb',
    'libzstd1=1.5.7+dfsg-3': 'pool/main/libz/libzstd/libzstd1_1.5.7+dfsg-3_amd64.deb',
    'libtinfo6=6.6+20251231-1': 'pool/main/n/ncurses/libtinfo6_6.6+20251231-1_amd64.deb',
    'zlib1g=1:1.3.dfsg+really1.3.1-1ubuntu3.2': 'pool/main/z/zlib/zlib1g_1.3.dfsg+really1.3.1-1ubuntu3.2_amd64.deb',
}
# Only absent SONAMEs are added. Existing, possibly incompatible libraries are
# never described as missing or replaced; runtime validation still fails closed.
OPTIONAL_LIBS = (
    ('liburiparser.so.1', 'liburiparser1=0.9.8+dfsg-2build1', '5b277b46cb02f35e7dc473a24e14528046cd31790560fba548750b3f049313fa'),
    ('libxml2.so.16', 'libxml2-16=2.15.2+dfsg-0.1ubuntu0.3', 'e82ce35fd61483c1febf83232e76e54a296a6a78391983a24a904ff640b75c09'),
    ('libxslt.so.1', 'libxslt1.1=1.1.45-0.1', 'd2ad5edf215939cc0fe74ca6cb9910060915233032a7c7074d4f206702c802a1'),
    ('libjansson.so.4', 'libjansson4=2.14-2build4', '1dc986ac3cf112384919d1a339a952e8a86bede9890a4489c016fdc266a036ca'),
    ('libsqlite3.so.0', 'libsqlite3-0=3.46.1-9ubuntu0.3', 'ff4b5a1e7c028a4bcc30076e4d8197aad1a910df44f4dc8dcf253e9ee9a3a367'),
    ('libedit.so.2', 'libedit2=3.1-20251016-1', '22338fcbcaae99f67ca7b2e20d1730bc29d3c02bcd2414e457f99be96442ee29'),
    ('libffi.so.8', 'libffi8=3.5.2-4', '4a7423124bbd459c0aa38b7389ec7802fa6899654767a95fc27de70967fedd48'),
    ('libbsd.so.0', 'libbsd0=0.12.2-2build2', '62019928a6baeaba8d12d2d4cb7c1e4c9a9550a1eb4541b8de0cacfeae1d09e3'),
    ('libmd.so.0', 'libmd0=1.1.0-2build4', 'da684bb562e167721ae38366586aaee0b4cc580b9ee6d0220128b15ef9c5be75'),
    ('libcap.so.2', 'libcap2=1:2.75-10ubuntu2', '150603a0792b1d22aa0bde0a26c27b413018c799284003e4b43cba587a5b3a18'),
    ('libzstd.so.1', 'libzstd1=1.5.7+dfsg-3', '34365d611ccf1f717f90a92fbe52ed96ae1829ab9be363c68a83563322797f8f'),
    ('libtinfo.so.6', 'libtinfo6=6.6+20251231-1', '42705a701a98d84c203c6f96f08c6fd6a29a1ef978683e1ffbf0e27535b20ddb'),
    ('libz.so.1', 'zlib1g=1:1.3.dfsg+really1.3.1-1ubuntu3.2', '10084666f747247550c3e82f9a12cbfd9184c19241a42eb34d8893ecb8e03b35'),
)
WHEEL_URL = ('https://files.pythonhosted.org/packages/fa/a8/5b41e0da817d64113292ab1f8247140aac61cbf6cfd085d6a0fa77f4984f/'
             'websockets-15.0.1-py3-none-any.whl')
WHEEL_SHA256 = 'f7a866fbc1e97b5c617ee4116daaa09b722101d4a3c170c787450ba409f9736f'


def fail(message):
    raise RuntimeError(message)


class HTTPSOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme.lower() != 'https':
            raise urllib.error.URLError('Non-HTTPS dependency redirect refused')
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def download_https(url, limit, description):
    hint = (' Retry installation after checking the network and dependency availability; '
            'if it persists, contact the maintainer. Existing data and dependencies were not replaced.')
    if urllib.parse.urlsplit(url).scheme.lower() != 'https':
        fail('Non-HTTPS dependency URL refused.' + hint)
    try:
        # A new opener applies the current proxy and TLS defaults on each call,
        # without modifying the process-wide urllib opener.
        opener = urllib.request.build_opener(HTTPSOnlyRedirectHandler())
        with opener.open(url, timeout=45) as response:
            return response.read(limit + 1)
    except urllib.error.HTTPError as error:
        fail('Could not download ' + description + ': HTTP ' + str(error.code) + '.' + hint)
    except (OSError, http.client.HTTPException) as error:
        fail('Could not download ' + description + ': ' + str(error) + '.' + hint)


def no_symlink(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        fail('An absolute path without .. is required: ' + str(path))
    current = Path('/')
    for component in path.parts[1:]:
        current /= component
        if current.is_symlink():
            fail('Symlink path refused; existing data left unchanged: ' + str(current))


def private_dir(path):
    no_symlink(path)
    Path(path).mkdir(mode=0o700, parents=True, exist_ok=True)
    no_symlink(path)
    st = Path(path).stat()
    if st.st_uid != os.getuid() or st.st_mode & 0o077:
        fail('Private directory must belong to this user and not be group/world accessible: ' + str(path))


def rename_new(source, target):
    # Linux renameat2 prevents replacing even an empty directory created by another process.
    libc = ctypes.CDLL(None, use_errno=True)
    if not hasattr(libc, 'renameat2'):
        fail('renameat2 is required to avoid replacing existing dependencies')
    result = libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1)
    if result:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(target))


def check_os(require_wsl):
    os_release = Path('/etc/os-release').read_text(encoding='utf-8')
    values = dict(line.split('=', 1) for line in os_release.splitlines() if '=' in line)
    if (values.get('ID', '').strip('"') != 'ubuntu' or
            values.get('VERSION_ID', '').strip('"') != '26.04' or platform.machine() != 'x86_64'):
        fail('Ubuntu 26.04 amd64 is required. No system settings were changed.')
    if require_wsl and 'microsoft-standard-wsl2' not in platform.release().lower():
        fail('The selected distribution is not WSL2. Existing WSL settings were not changed.')
    for program in ('dpkg', 'dpkg-deb', 'apt-get', 'ldd', 'ldconfig'):
        if not shutil.which(program):
            fail('Required system tool is missing: ' + program + '. Install it using your normal OS administration process.')


def runtime_ok(runtime):
    no_symlink(runtime)
    required = ('usr/sbin/asterisk', 'usr/lib/x86_64-linux-gnu/asterisk/modules/app_audiosocket.so',
                'usr/lib/x86_64-linux-gnu/asterisk/modules/chan_pjsip.so',
                'usr/share/asterisk/documentation/core-en_US.xml')
    if not runtime.is_dir() or any(not (runtime / name).is_file() for name in required):
        return False
    env = {**os.environ, 'LD_LIBRARY_PATH': str(runtime / 'usr/lib/x86_64-linux-gnu')}
    for name in required[:3]:
        result = subprocess.run(['ldd', str(runtime / name)], env=env, capture_output=True, text=True, timeout=15)
        if result.returncode or 'not found' in result.stdout or 'not found' in result.stderr:
            fail('A required system shared library is unavailable or incompatible: ' + name + '\n'
                 + result.stdout + result.stderr)
    result = subprocess.run([str(runtime / required[0]), '-V'], env=env, capture_output=True, text=True, timeout=15)
    if result.returncode or '22.5.2' not in result.stdout:
        return False
    return True


def download_debs(directory, packages):
    for package, expected in packages:
        path = PACKAGE_PATHS[package]
        content = download_https('https://archive.ubuntu.com/ubuntu/' + path, 16_000_000, package)
        if len(content) > 16_000_000 or hashlib.sha256(content).hexdigest() != expected:
            fail('Downloaded package hash mismatch or oversized download: ' + package +
                 '. Do not use it; retry or contact the maintainer. Existing data and dependencies were not replaced.')
        with (directory / path.rsplit('/', 1)[1]).open('xb') as output:
            output.write(content)


def prepare_runtime(private):
    base = private / '.sortie-env'
    private_dir(base)
    configured = os.environ.get('DENWAMATE_RUNTIME')
    runtime = Path(configured) if configured else base / 'runtime'
    no_symlink(runtime)
    if runtime.exists():
        if not runtime_ok(runtime):
            fail('Existing runtime is incomplete or incompatible; left unchanged: ' + str(runtime))
        print('Reusing compatible runtime: ' + str(runtime), flush=True)
        return runtime
    if configured and runtime != base / 'runtime':
        fail('Custom runtime is missing; it will not be created or replaced: ' + str(runtime))
    with tempfile.TemporaryDirectory(prefix='runtime-stage-', dir=base) as temporary:
        stage = Path(temporary)
        downloads = stage / 'downloads'
        downloads.mkdir(mode=0o700)
        cache = subprocess.run(['ldconfig', '-p'], check=True, capture_output=True, text=True, timeout=20).stdout
        available = {line.split()[0] for line in cache.splitlines() if '=>' in line}
        missing = [(package, sha) for soname, package, sha in OPTIONAL_LIBS if soname not in available]
        download_debs(downloads, [*zip(APT_PACKAGES, PACKAGES.values()), *missing])
        expected_hashes = set(PACKAGES.values()) | {item[1] for item in missing}
        files = sorted(downloads.iterdir())
        actual_hashes = {hashlib.sha256(path.read_bytes()).hexdigest() for path in files if path.is_file()}
        if len(files) != len(expected_hashes) or actual_hashes != expected_hashes:
            fail('Downloaded package set or hash does not match the pinned dependencies')
        payload = stage / 'runtime'
        payload.mkdir(mode=0o700)
        for path in files:
            subprocess.run(['dpkg-deb', '-x', str(path), str(payload)], check=True, timeout=120)
        if not runtime_ok(payload):
            fail('Downloaded runtime failed its compatibility check')
        rename_new(payload, runtime)
    print('Private runtime ready: ' + str(runtime), flush=True)
    return runtime


def python_status(python, env):
    code = ("import importlib.util,sys\n"
            "s=importlib.util.find_spec('websockets')\n"
            "if s is None: sys.exit(10)\n"
            "import websockets\nfrom websockets.sync.server import serve\n"
            "sys.exit(0 if websockets.__version__ == '15.0.1' else 11)\n")
    result = subprocess.run([str(python), '-c', code], env=env, capture_output=True, text=True, timeout=20)
    return result.returncode, result.stderr


def prepare_python(private):
    base = private / '.sortie-env'
    private_dir(base)
    existing = base / 'python'
    no_symlink(existing)
    if existing.exists():
        python = existing / 'bin/python'
        if not python.is_file():
            fail('Existing Python environment is incomplete; left unchanged: ' + str(existing))
        status, detail = python_status(python, os.environ)
        if status:
            fail('Existing Python environment has missing or incompatible websockets; left unchanged: ' + detail)
        return python, None
    python = shutil.which('python3')
    if not python:
        fail('python3 is required')
    status, detail = python_status(python, os.environ)
    if status == 0:
        return python, None
    if status != 10:
        fail('Existing websockets is incompatible or broken; left unchanged: ' + detail)
    target = base / 'websockets-15.0.1'
    no_symlink(target)
    env = {**os.environ, 'PYTHONPATH': str(target) + (os.pathsep + os.environ['PYTHONPATH'] if os.environ.get('PYTHONPATH') else '')}
    if target.exists():
        if python_status(python, env)[0] != 0:
            fail('Existing private websockets is incompatible; left unchanged: ' + str(target))
        return python, target
    with tempfile.TemporaryDirectory(prefix='python-stage-', dir=base) as temporary:
        stage = Path(temporary)
        wheel = download_https(WHEEL_URL, 4_000_000, 'websockets wheel')
        if len(wheel) > 4_000_000 or hashlib.sha256(wheel).hexdigest() != WHEEL_SHA256:
            fail('Downloaded websockets wheel hash mismatch or oversized download. '
                 'Do not use it; retry or contact the maintainer. Existing data and dependencies were not replaced.')
        import io
        payload = stage / 'websockets-15.0.1'
        payload.mkdir(mode=0o700)
        with zipfile.ZipFile(io.BytesIO(wheel)) as archive:
            for item in archive.infolist():
                parts = Path(item.filename).parts
                if (not parts or parts[0] not in ('websockets', 'websockets-15.0.1.dist-info') or item.is_dir()):
                    continue
                if '..' in parts or item.filename.startswith('/') or item.file_size > 2_000_000:
                    fail('Unsafe wheel member')
                destination = payload.joinpath(*parts)
                destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                destination.write_bytes(archive.read(item))
        stage_env = {**env, 'PYTHONPATH': str(payload) + (os.pathsep + os.environ['PYTHONPATH'] if os.environ.get('PYTHONPATH') else '')}
        if python_status(python, stage_env)[0] != 0:
            fail('Downloaded websockets failed its compatibility check')
        rename_new(payload, target)
    return python, target

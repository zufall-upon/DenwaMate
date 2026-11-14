"""Private pre-ledger observations. Missing data is never an empty campaign."""
import ast
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from private_store import PrivateKeyStore

DIRECTORY = Path(os.environ.get('DENWAMATE_PRIVATE', '/home/user/_temp/DenwaMate')) / 'budget-private'
LEGACY_BUDGET_SHA256 = '10b453271fc9c1b9a3750620fdcbfa5a8f87c95caf85d0aa0fb699e38f8c5031'
LEGACY_SETUP_SHA256 = '55a0e6fa6a308f03d3cb8891efe813b0796ceb5ae16535129997415860402fda'


def validate(data):
    if (not isinstance(data, dict) or set(data) != {'version', 'seconds', 'earliest', 'latest',
            'responses_min_calls', 'live_capture_directory'} or type(data['version']) is not int or data['version'] != 1):
        raise ValueError('invalid private budget baseline')
    seconds = data['seconds']
    if (not isinstance(seconds, list) or not 1 <= len(seconds) <= 2000 or
            any(value is not None and (type(value) not in (int, float) or not 0 <= value <= 86400) for value in seconds) or
            type(data['responses_min_calls']) is not int or not 0 <= data['responses_min_calls'] <= 1000):
        raise ValueError('invalid private budget observations')
    times = []
    for key in ('earliest', 'latest'):
        value = data[key]
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', value):
            raise ValueError('invalid private budget period')
        times.append(datetime.fromisoformat(value[:-1] + '+00:00'))
    if times[0] > times[1]:
        raise ValueError('invalid private budget period')
    capture = data['live_capture_directory']
    if capture is not None and (not isinstance(capture, str) or not Path(capture).is_absolute() or '..' in Path(capture).parts):
        raise ValueError('invalid private capture directory')
    return data


def load(directory=DIRECTORY):
    parent = PrivateKeyStore(directory)._directory()
    try:
        fd = os.open('baseline.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK, dir_fd=parent)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                    stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or info.st_size > 65536):
                raise ValueError('unsafe private budget baseline')
            with os.fdopen(fd, encoding='utf-8') as source:
                fd = None
                return validate(json.load(source))
        finally:
            if fd is not None:
                os.close(fd)
    finally:
        os.close(parent)


def save_new(data, directory):
    payload = (json.dumps(validate(data), sort_keys=True) + '\n').encode('utf-8')
    parent = PrivateKeyStore(directory)._directory(create=True)
    try:
        fd = os.open('baseline.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=parent)
        try:
            os.fchmod(fd, 0o600)
            while payload:
                count = os.write(fd, payload)
                if count <= 0:
                    raise OSError('private budget baseline write failed')
                payload = payload[count:]
            os.fsync(fd)
        finally:
            os.close(fd)
        os.fsync(parent)
    finally:
        os.close(parent)


def from_legacy(budget, setup):
    """Read literals from one supported old source, without importing/executing it."""
    if (hashlib.sha256(budget).hexdigest() != LEGACY_BUDGET_SHA256 or
            hashlib.sha256(setup).hexdigest() != LEGACY_SETUP_SHA256):
        raise ValueError('unsupported legacy source; no baseline inferred')
    def constants(raw):
        return {node.targets[0].id: ast.literal_eval(node.value)
                for node in ast.parse(raw).body if isinstance(node, ast.Assign) and
                len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) and
                node.targets[0].id in {'HISTORY', 'HISTORY_EARLIEST', 'HISTORY_LATEST', 'LIVE_CAPTURE_DIRECTORY'}}
    old, capture = constants(budget), constants(setup)
    tree = ast.parse(budget)
    floor = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == '_observed_floor')
    minimum = next(ast.literal_eval(node.value)[1] for node in floor.body if isinstance(node, ast.Assign) and
                   isinstance(node.targets[0], ast.Tuple) and
                   [item.id for item in node.targets[0].elts] == ['max_input', 'max_calls'])
    return validate({'version': 1, 'seconds': list(old['HISTORY']), 'earliest': old['HISTORY_EARLIEST'],
                     'latest': old['HISTORY_LATEST'], 'responses_min_calls': minimum,
                     'live_capture_directory': capture['LIVE_CAPTURE_DIRECTORY']})

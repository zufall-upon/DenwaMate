"""PoC-only, owner-private credential file; never search other key sources."""
import os
import fcntl
from pathlib import Path
import secrets
import stat
import threading


DEFAULT_DIRECTORY = Path(os.environ.get('DENWAMATE_PRIVATE', '/home/user/_temp/DenwaMate')) / 'application-private'


def valid_key(key):
    return (isinstance(key, str) and 1 <= len(key) <= 4096 and
            all(33 <= ord(c) <= 126 for c in key))


class PrivateKeyStore:
    """Directory-fd traversal refuses symlinks, unsafe ownership and modes.

    This is plaintext protection against accidental exposure, not a keystore or
    a defense against another process running as the same user.
    """
    def __init__(self, directory=DEFAULT_DIRECTORY):
        self.directory = Path(directory)
        if not self.directory.is_absolute() or '..' in self.directory.parts:
            raise ValueError('invalid private directory')
        self._lock = threading.RLock()
        self._lease = None

    def _directory(self, create=False, lease=False):
        with self._lock:
            return self._directory_locked(create, lease)

    def _directory_locked(self, create, lease):
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        fd = os.open('/', flags)
        try:
            parts = self.directory.parts[1:]
            for index, part in enumerate(parts):
                leaf = index == len(parts) - 1
                if leaf and create:
                    try:
                        os.mkdir(part, 0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                child = os.open(part, flags, dir_fd=fd)
                try:
                    info = os.fstat(child)
                    if (info.st_uid not in (0, os.getuid()) or info.st_mode & 0o022 or
                            (leaf and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700))):
                        raise ValueError('unsafe private directory')
                except BaseException:
                    os.close(child)
                    raise
                os.close(fd)
                fd = child
            if self._lease is not None:
                current, held = os.fstat(fd), os.fstat(self._lease)
                if (current.st_dev, current.st_ino) != (held.st_dev, held.st_ino):
                    raise ValueError('private directory changed')
            elif lease:
                # A second owning server must not delete a key retained by the
                # first server's prepared/running trial. No lock file is needed.
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._lease = os.dup(fd)
            return fd
        except BaseException:
            os.close(fd)
            raise

    def close(self):
        with self._lock:
            if self._lease is not None:
                os.close(self._lease)
                self._lease = None

    @staticmethod
    def _open_key(directory):
        fd = os.open('api-key', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or
                    stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1 or info.st_size > 4096):
                raise ValueError('unsafe private key file')
            return fd
        except BaseException:
            os.close(fd)
            raise

    def exists(self):
        try:
            directory = self._directory()
        except FileNotFoundError:
            return False
        try:
            try:
                fd = self._open_key(directory)
            except FileNotFoundError:
                return False
            os.close(fd)
            return True
        finally:
            os.close(directory)

    def load(self):
        directory = self._directory(lease=True)
        try:
            fd = self._open_key(directory)
            try:
                data = os.read(fd, 4097).decode('ascii')
            finally:
                os.close(fd)
            if not valid_key(data):
                raise ValueError('invalid private key file')
            return data
        finally:
            os.close(directory)

    def save(self, key):
        if not valid_key(key):
            raise ValueError('invalid key')
        directory = self._directory(create=True, lease=True)
        temp = '.key-' + secrets.token_hex(16)
        created = False
        try:
            try:
                old = self._open_key(directory)
            except FileNotFoundError:
                pass
            else:
                os.close(old)
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                         0o600, dir_fd=directory)
            created = True
            try:
                os.fchmod(fd, 0o600)
                data = key.encode('ascii')
                while data:
                    count = os.write(fd, data)
                    if count <= 0:
                        raise OSError('write failed')
                    data = data[count:]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temp, 'api-key', src_dir_fd=directory, dst_dir_fd=directory)
            created = False
            os.fsync(directory)
        finally:
            try:
                if created:
                    os.unlink(temp, dir_fd=directory)
            except FileNotFoundError:
                pass
            finally:
                os.close(directory)

    def delete(self):
        try:
            directory = self._directory(lease=True)
        except FileNotFoundError:
            return
        try:
            try:
                fd = self._open_key(directory)
            except FileNotFoundError:
                return
            os.close(fd)
            os.unlink('api-key', dir_fd=directory)
            os.fsync(directory)
        finally:
            os.close(directory)

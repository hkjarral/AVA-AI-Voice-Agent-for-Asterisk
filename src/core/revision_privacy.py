"""Private Admin journal fingerprints, including verification of old signed engine receipts."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import stat
import tempfile


def installation_key(database):
    return _installation_key_and_identity(database)[0]


def _installation_key_and_identity(database, *, create=True):
    path = Path(database).with_name('revision-state.key')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if not create:
            raise
        # Publish all 32 bytes atomically when multiple Admin workers start together.
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
            try:
                temp.write(os.urandom(32))
                temp.flush()
                os.fsync(temp.fileno())
                try:
                    os.link(temp.name, path)
                    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                except FileExistsError:
                    pass
            finally:
                os.unlink(temp.name)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as file:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError('Invalid revision key file')
        os.fchmod(fd, 0o600)
        key = file.read(33)
    if len(key) != 32:
        raise ValueError('Invalid revision key')
    return key, (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size)


def private_digest(key, domain, *parts):
    # Length-delimited fields make paths, target names and values unambiguous.
    mac = hmac.new(key, digestmod=hashlib.sha256)
    for part in (domain, *parts):
        data = part.encode('utf-8', errors='surrogatepass')
        mac.update(len(data).to_bytes(8, 'big'))
        mac.update(data)
    return mac.hexdigest()


def document_digest(key, fingerprint):
    if fingerprint.startswith('h1:') and len(fingerprint) == 67:
        return fingerprint
    return 'h1:' + private_digest(key, 'document', fingerprint)


def receipt_digest(key, pairs):
    keyed = sorted((document_digest(key, a), document_digest(key, b)) for a, b in pairs)
    return 'h1:' + private_digest(key, 'engine-receipt', json.dumps(keyed, separators=(',', ':')))

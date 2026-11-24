"""Install-local fingerprints shared by the Admin journal and engine migration receipts."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import stat
import tempfile


def installation_key(database):
    path = Path(database).with_name('revision-state.key')
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        # Publish all 32 bytes atomically even if the engine and Admin start together.
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
            try:
                temp.write(os.urandom(32))
                temp.flush()
                os.fsync(temp.fileno())
                try:
                    os.link(temp.name, path)
                except FileExistsError:
                    pass
            finally:
                os.unlink(temp.name)
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as file:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('Invalid revision key file')
        os.fchmod(fd, 0o600)
        key = file.read(33)
    if len(key) != 32:
        raise ValueError('Invalid revision key')
    return key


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

"""Install only an old synthetic gateway hash to exercise pre-upgrade state."""
import hashlib
import secrets
import time

from services.accounts import AccountStore


def legacy_token():
    token = 'avs_' + secrets.token_urlsafe(32)
    from services.service_identities import ensure_service_token
    ensure_service_token('assistant')
    with AccountStore().transaction() as db:
        db.execute('INSERT OR REPLACE INTO service_tokens(name,token_hash,created_at) VALUES(?,?,?)',
                   ('gateway', hashlib.sha256(token.encode('ascii')).hexdigest(), int(time.time())))
    return token

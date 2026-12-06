"""Revocation and purge of what the assistant container retained.

The chat memory invalidation triggers (relink, unlink, access change, group change,
forget, idle expiry) retire the room; ``agent_store``'s trigger on that retirement bumps
the conversation epoch, revokes its open investigations and queues a revocation here.
Core then POSTs ``/revoke``. Every bootstrap also returns the full revoked and purge
lists, so a revocation made while the container was away is never lost.
"""
from contextlib import closing
import time

from services import agent_store

_now = time.time
EVENT_DAYS = 30


def pending():
    with closing(agent_store.store()._connect()) as db:
        return [r[0] for r in db.execute("SELECT investigation FROM agent_revocations WHERE sent_at IS NULL ORDER BY revoked_at LIMIT 256")]


def purge_due(now=None):
    now = _now() if now is None else now
    with closing(agent_store.store()._connect()) as db:
        # purge_after -1 marks a purge the container acknowledged.
        return [r[0] for r in db.execute("""SELECT id FROM agent_investigations WHERE state='closed'
            AND coalesce(purge_after, 0) >= 0 AND coalesce(purge_after, closed_at + ?) <= ?
            ORDER BY closed_at LIMIT 256""", (EVENT_DAYS * 86400, now))]


def bootstrap_lists():
    with closing(agent_store.store()._connect()) as db:
        revoked = [r[0] for r in db.execute("""SELECT investigation FROM agent_revocations
            WHERE revoked_at > ? ORDER BY revoked_at LIMIT 1024""", (_now() - EVENT_DAYS * 86400,))]
    return revoked, purge_due()


def mark_sent(investigations, purged=()):
    with agent_store.store().transaction() as db:
        db.executemany("UPDATE agent_revocations SET sent_at=? WHERE investigation=?",
                       [(_now(), ident) for ident in investigations])
        # A purged investigation is closed for good; its Core row stays as the receipt.
        db.executemany("UPDATE agent_investigations SET purge_after=-1 WHERE id=? AND state='closed'",
                       [(ident,) for ident in purged])


async def send():
    """Push queued revocations and due purges; returns the agent's deletion counts or None."""
    import asyncio
    from services import agent_client
    investigations = await asyncio.to_thread(pending)
    purge = await asyncio.to_thread(purge_due)
    if not investigations and not purge:
        return None
    try:
        status, data = await agent_client.post("/revoke", {"investigations": investigations, "purge": purge})
    except agent_client.AgentUnavailable:
        return None
    if status == 200 and isinstance(data, dict) and isinstance(data.get("deleted"), dict):
        await asyncio.to_thread(mark_sent, investigations, purge)
        return data["deleted"]
    return None

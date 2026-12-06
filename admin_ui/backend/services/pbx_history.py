"""Store the managed PBX change receipt without accepting helper pre-images or credentials."""
import hashlib
import json
from pathlib import PurePosixPath
import re

from pbx_helper import extensions
from pbx_helper.blocks import find_block
from services.revisions import Actor, RevisionStore

UNDO_REASON = "Review and undo this change in Asterisk setup."
UNDO_LINK = "/asterisk#pbx-setup"
_FILES = {"dialplan":"extensions_custom.conf","ari":"ari_additional_custom.conf","env":".env"}
_FIELDS = {"target","path","before_sha256","after_sha256","masked_preview"}
_HEX = re.compile("[a-f0-9]{64}")
_ARI = re.compile(r"\[ava(?:-[a-f0-9]{4})?\]\ntype=user\nread_only=no\n(?:password_format=plain\n)?password=\*{8}\n?")
_GENERATED_COMMENT = "; Add to /etc/asterisk/extensions_custom.conf (FreePBX) or your included custom dialplan"
_DIALPLAN = re.compile(
    r"\[(?:from-ai-agent-[A-Za-z0-9_-]{1,64}|ava-selftest|from-internal-custom)\]"
    r"|exten => s,1,NoOp\(AVA agent [A-Za-z0-9_.-]{1,64}\)"
    r"|same => n,(?:Set\(AI_AGENT=[A-Za-z0-9_.-]{1,64}\)|Stasis\([A-Za-z0-9_.-]{1,64}\)|Hangup\(\)|Echo\(\))"
    r"|exten => s,1,Answer\(\)"
    r"|exten => [0-9]{1,16},1,Goto\(from-ai-agent-[A-Za-z0-9_-]{1,64},s,1\)"
)


def _invalid():
    return ValueError("Invalid PBX setup history receipt.")


def _safe_body(kind, preview, undo):
    if not isinstance(preview, str) or len(preview) > 65536:
        raise _invalid()
    if not preview:
        if undo or kind == "env":
            return ""
        raise _invalid()
    if kind == "env":
        raise _invalid()
    # A C1 preview may contain a leading newline, markers, and the no-EOL
    # provenance line. Persist only the generated body inside that boundary.
    block = find_block(preview.encode())
    if block.kind != "present":
        raise _invalid()
    text = block.body.decode("utf-8")
    if kind == "ari" and not _ARI.fullmatch(text):
        raise _invalid()
    if kind == "dialplan":
        try:
            routes = extensions.routes(text)
            checked = extensions.without_phone_context(text, routes)
        except ValueError:
            raise _invalid() from None
        for line in checked.splitlines():
            if not line or line == _GENERATED_COMMENT or _DIALPLAN.fullmatch(line.strip()):
                continue
            route = extensions.ROUTE.fullmatch(line)
            if not (route and route[2] == extensions.PHONE_CONTEXT and route[1] in routes):
                raise _invalid()
        if not checked.strip():
            raise _invalid()
    return text


def record_pbx_setup(run_id, actor: Actor, entries, *, undo=False, recovered=False):
    if (not isinstance(run_id,str) or not re.fullmatch("[a-f0-9]{32}", run_id)
            or actor.type not in {"user","system"} or not actor.id or type(undo) is not bool
            or type(recovered) is not bool or (undo and recovered)
            or not isinstance(entries,(list,tuple)) or not 1 <= len(entries) <= 3):
        raise _invalid()
    changes = []
    seen = set()
    for entry in entries:
        if not isinstance(entry,dict) or entry.keys() != _FIELDS:
            raise _invalid()
        kind, path = entry["target"], entry["path"]
        if (kind not in _FILES or kind in seen or not isinstance(path,str) or len(path)>4096
                or not path.startswith("/") or not path.isprintable()
                or any(p in (".","..","") for p in path[1:].split("/"))
                or PurePosixPath(path).name != _FILES[kind]):
            raise _invalid()
        if recovered and entry["masked_preview"] != "":
            raise _invalid()
        before, after = entry["before_sha256"], entry["after_sha256"]
        if not all(isinstance(value,str) and _HEX.fullmatch(value) for value in (before,after)):
            raise _invalid()
        seen.add(kind)
        changes.append({"path":kind,"before":{"file":path,"sha256":before},
                        "after":{"file":path,"sha256":after,"managed_block":_safe_body(kind,entry["masked_preview"],undo or recovered)}})
    changes.sort(key=lambda e:e["path"])
    store = RevisionStore()
    payload = json.dumps(changes, sort_keys=True, ensure_ascii=False)
    group = "pbx-setup:" + run_id
    summary = "Asterisk setup undone" if undo else "Asterisk setup applied"
    if recovered:
        summary = "Interrupted Asterisk setup recovered"
    fingerprint = store.document_digest(hashlib.sha256(payload.encode()).hexdigest())
    with store._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        prior = db.execute("SELECT rev,summary,new_hash,actor_id,actor_type,actor_principal_id FROM config_revisions "
                           "WHERE group_id=? AND target='pbx_setup'", (group,)).fetchone()
        if prior is not None:
            if tuple(prior)[1:] != (summary, fingerprint, actor.id, actor.type, actor.principal_id):
                raise ValueError("This PBX run already has a different history receipt.")
            return prior["rev"]
        return db.execute("""INSERT INTO config_revisions
            (ts,actor_id,actor_type,actor_principal_id,target,summary,changes,inverse,
             base_hash,new_hash,has_secret_change,state,group_id)
            VALUES (?,?,?,?,'pbx_setup',?,?,'[]','',?,0,'committed',?)""",
            (store._now(), actor.id, actor.type, actor.principal_id, summary, payload, fingerprint, group)).lastrowid


def revision_for(run_id: str) -> int | None:
    """Find the committed receipt after an interruption between history and run sealing."""
    if not isinstance(run_id, str) or not re.fullmatch("[a-f0-9]{32}", run_id):
        raise _invalid()
    with RevisionStore()._connect() as db:
        row = db.execute(
            "SELECT rev FROM config_revisions WHERE group_id=? AND target='pbx_setup' AND state='committed'",
            ("pbx-setup:" + run_id,),
        ).fetchone()
    return row["rev"] if row else None

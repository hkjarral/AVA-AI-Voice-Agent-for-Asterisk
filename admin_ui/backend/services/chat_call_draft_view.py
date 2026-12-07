"""Read the entire frozen draft only through its original current account/link."""
import re
import sqlite3

from services import chat_authority, chat_approval, chat_links
from services.accounts import AccountStore, _account
from services.principal import Principal
from src.core import oneshot_jobs as jobs
from src.core.oneshot_content import BOUNDARY, CallContent, agent_tools, agent_hash


class Unavailable(ValueError):
    pass


def read(actor, job_id):
    if (not isinstance(actor, Principal) or actor.kind != "user" or actor.on_behalf_of is not None
            or actor.id == "recovery" or not actor.is_admin or not actor.has("outbound.call")
            or not isinstance(job_id, str) or not re.fullmatch(r"[a-f0-9]{32}", job_id)):
        raise Unavailable()
    try:
        job = jobs.get(job_id)
        if (not job or job["account_id"] != actor.id or job["state"] != "draft"
                or jobs._clock() >= job["expires"] or not job["content"] or job.get("saved_prompt") == 0):
            raise Unavailable()
        content = CallContent.model_validate(job["content"], strict=True)
        selected_agent=jobs.agent_row(job["agent_slug"])
        if (agent_hash(selected_agent) != job["baseline"]
                or jobs._hash(job["job_id"],job["version"],job["agent_slug"],job["baseline"],content) != job["content_hash"]):
            raise Unavailable()
        from services.chat_call_web import origin
        store = chat_links._store()
        with store.transaction() as db:
            row = store._named(db, actor.id)
            account = _account(row) if row is not None else None
            if (account is None or account.disabled or account.is_recovery or account.role != "admin"
                    or "outbound.call" not in account.capabilities):
                raise Unavailable()
            source = origin(actor, job, db)
            if source is None:
                raise Unavailable()
            person, room = source
            if (person.on_behalf_of.id != actor.id or not chat_authority.current_in(db, AccountStore, person)
                    or chat_approval._scope(person,room) != job["binding"]):
                raise Unavailable()
            author = {"id":account.id,"name":account.username}
        # Exact source text is returned whole. The version/hash, not page count
        # or a truncated excerpt, is sent back by the explicit approval POST.
        if jobs._clock() >= job["expires"]:
            raise Unavailable()
        return {"job_id":job["job_id"],"version":job["version"],"content_hash":job["content_hash"],
                "state":job["state"],"created":job["created"],"expires":job["expires"],
                "agent_slug":job["agent_slug"],"tools":agent_tools(selected_agent),"authored_by":author,
                "prompt_source":"agent_saved" if job.get("saved_prompt") else "operator",
                "fixed_boundary":BOUNDARY,**content.model_dump()}
    except Unavailable:
        raise
    except (ValueError,TypeError,KeyError,OSError,sqlite3.Error):
        raise Unavailable() from None

"""Core issues and consumes a frozen call draft only for its authorized direct chat."""

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.core import oneshot_jobs as jobs, oneshot_controls as controls
from src.core.oneshot_content import CallContent, TOOLS, agent_hash
from services import chat_approval
from services.chat_action_dispatch import AwaitingEvidence, Refuse, Unknown


class CallInput(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    number: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=400)
    recipient: str = Field(default="", max_length=100)
    greeting: str | None = Field(default=None, min_length=1, max_length=600)
    prompt: str | None = Field(default=None, min_length=1, max_length=9000)


class BoundCall(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)
    job_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    version: int = Field(ge=1)
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    binding: str = Field(pattern=r"^[a-f0-9]{64}$")


def _bound(job):
    return BoundCall.model_validate({key: job[key] for key in BoundCall.model_fields})


def _authorized(person):
    from services.chat_actions import direct

    return (
        direct(person) and person.on_behalf_of.is_admin and person.has("outbound.call")
    )


def prepare(person, inputs, *, room):
    from services import oneshot_controls, chat_call_flow

    if not chat_call_flow.boot_current(person):
        return Refuse(
            "AVA has not heard from this chat connection recently. Open AVA Bot, check the connection, then request the call again."
        )
    if not _authorized(person):
        return Refuse(
            "A linked administrator needs permission to place outbound calls."
        )
    try:
        with oneshot_controls.connection() as db:
            config = controls.read_in(db)
        if config["window_start"] is None:
            return Refuse(controls.SETUP_STEPS)
        row = jobs.agent_row(config["outbound_agent_slug"])
        agent_hash(row)
        data = inputs.model_dump(exclude_none=True)
        data.setdefault("prompt", row["prompt"])
        data.setdefault("greeting", row["greeting"])
        content = CallContent.model_validate(data)
        scope = chat_approval._scope(person, room)
        job = jobs.create_draft(person.on_behalf_of.id, scope, row["slug"], content)
        from services import chat_call_web
        chat_call_web.remember(person, room, job)
        return _bound(job)
    except ValidationError:
        return Refuse(
            "The number or call wording is incomplete or too long. Check the destination and wording, then request a new draft."
        )
    except ValueError:
        return Refuse(
            "Open AVA Bot → Calling. Choose an active outbound agent with the required tools and check its greeting and instructions."
        )


def for_bound(person, room, job, operator_quotes=None):
    from services import chat_actions

    if (
        not _authorized(person)
        or job["binding"] != chat_approval._scope(person, room)
        or job["account_id"] != person.on_behalf_of.id
    ):
        return None
    bound = _bound(job)
    if precheck(person, bound) is not None:
        return None
    return chat_actions.card_for_bound(
        person, room, chat_actions.ACTIONS["call.place"], bound, operator_quotes
    )


def preview(inputs):
    row = jobs.get(inputs.job_id)
    if _bound(row) != inputs or not row["content"]:
        raise ValueError("Call draft changed.")
    draft = row["content"]
    instructions = draft["prompt"]
    return [
        ["Destination", draft["number"]],
        ["Recipient", draft["recipient"] or "Unnamed recipient"],
        ["Greeting", draft["greeting"]],
        ["Message", draft["message"]],
        ["Agent", row["agent_slug"]],
        ["Instructions", instructions],
        ["Enabled tools", ", ".join(sorted(TOOLS))],
        ["Version", str(inputs.version)],
        ["Review this draft", f"Send call review {inputs.job_id} in this chat."],
    ]


def precheck(person, inputs):
    from services.chat_call_flow import boot_current

    if not boot_current(person):
        return Refuse(
            "The chat connection changed or stopped reporting. Check AVA Bot and request a fresh review."
        )
    row = jobs.get(inputs.job_id)
    if (
        not _authorized(person)
        or not row
        or row["account_id"] != person.on_behalf_of.id
        or _bound(row) != inputs
        or row["state"] != "draft"
        or jobs._clock() >= row["expires"]
    ):
        return Refuse(
            "The call draft or your access changed. Request the call again to review it."
        )
    return None


def execute(person, inputs):
    from services import chat_authority, chat_call_flow

    if (
        not _authorized(person)
        or not chat_call_flow.boot_current(person)
        or not chat_authority.current(person)
    ):
        return Refuse("Your calling permission changed. No call was dispatched.")
    try:
        jobs.authorize(
            inputs.job_id,
            person.on_behalf_of.id,
            inputs.binding,
            inputs.version,
            inputs.content_hash,
        )
    except ValueError as exc:
        return Refuse(str(exc))
    from services.oneshot_wake import hint
    hint()
    return AwaitingEvidence(
        "Call approved. AVA is waiting for the engine and will report the recorded outcome here."
    )


def observe(inputs):
    row = jobs.get(inputs.job_id)
    if not row or row["state"] == "dispatch_unknown":
        return Unknown(
            "AVA cannot confirm the call outcome. Check Calling and Call History before taking further action."
        )
    if row["state"] in {"failed", "expired", "cancelled"}:
        return Refuse(
            "The call request ended. Check AVA Bot → Calling for its recorded status."
        )
    if row["state"] == "finished":
        return "The call ended. Its recorded result is available on the Calling tab."
    return None


def actions():
    from services.chat_actions import Action

    return {
        "call.place": Action(
            "call.place",
            "Place an outbound call",
            "The outbound agent calls the approved number once and may use its configured tools.",
            "outbound.call",
            "outbound.call",
            CallInput,
            False,
            5,
            preview,
            precheck,
            execute,
            prepare=prepare,
            bound_inputs=BoundCall,
            observe=observe,
            observation_timeout=720,
        )
    }

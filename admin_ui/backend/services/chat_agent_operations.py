"""Core-prepared agent activation/default cards through the normal audited writer."""

from uuid import uuid4
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agents_store import AgentsStore
from services import agent_writes, chat_authority
from services.admin_state_migration import journal_path
from services.chat_action_dispatch import Refuse
from services.config_actor import actor_from_principal
from services.config_writers import writer_lock


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class AgentInput(Strict):
    slug: str = Field(pattern=r"^[a-z0-9_]{1,64}$")


class EnabledInput(AgentInput):
    enabled: bool


class BoundInput(AgentInput):
    operation: Literal["enabled", "default"]
    enabled: bool | None
    state_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    target_id: str
    target_name: str = Field(max_length=240)
    default_before: str | None
    default_before_name: str = Field(max_length=240)
    default_after: str | None
    default_after_name: str = Field(max_length=240)


def _authorized(person, *, fresh=True):
    from services import chat_actions

    return (
        chat_actions.direct(person)
        and person.on_behalf_of.is_admin
        and person.has("config.approve")
        and (not fresh or chat_authority.current(person))
    )


def _rows(store):
    return [agent_writes._document(row) for row in store.list_all()]


def _fingerprint(rows):
    return agent_writes.snapshot_hash({row["slug"]: row for row in rows})


def _plan(rows, slug, enabled):
    target = next((row for row in rows if row["slug"] == slug), None)
    if target is None:
        return Refuse("AVA could not find that agent. Open Agents and choose an existing agent.")
    active = [row for row in rows if row["is_active"]]
    defaults = [row for row in rows if row["is_default"]]
    if len(defaults) != bool(active) or any(not row["is_active"] for row in defaults):
        return Refuse("Open Agents and check which active agent is the default, then request this change again.")
    previous = defaults[0]["slug"] if defaults else None
    desired = {row["slug"]: {"is_active": bool(row["is_active"]), "is_default": False} for row in rows}
    if enabled is None:
        if not target["is_active"]:
            return Refuse("This agent is turned off. Enable it in Agents before making it the default.")
        following = slug
    else:
        desired[slug]["is_active"] = enabled
        following = previous if previous != slug or enabled else None
        if following is None:
            following = next((row["slug"] for row in rows if desired[row["slug"]]["is_active"]), None)
    if following is not None:
        desired[following]["is_default"] = True
    return target, previous, following, desired


def _label(person, row):
    from assistant.redaction import redact_for
    from services.business_profile import _native_name

    name = " ".join(str(row["display_name"] or row["slug"]).split())
    name = "".join(c for c in name if c.isprintable() and c not in "?<>`")[:160]
    return _native_name(redact_for(person, name)) + " (" + row["slug"] + ")"


def _prepare(person, inputs, *, enabled):
    if not _authorized(person):
        return Refuse("An authorized administrator must request this change from their linked direct chat.")
    with writer_lock(journal_path()), AgentsStore() as store:
        store.conn.execute("BEGIN")
        rows = _rows(store)
        plan = _plan(rows, inputs.slug, enabled)
    if isinstance(plan, Refuse):
        return plan
    target, previous, following, _ = plan
    if (enabled is None and previous == inputs.slug) or (
        enabled is not None and bool(target["is_active"]) == enabled
    ):
        return Refuse("That agent already has the requested state.")
    by_slug = {row["slug"]: row for row in rows}
    return BoundInput(
        slug=inputs.slug,
        operation="default" if enabled is None else "enabled",
        enabled=enabled,
        state_hash=_fingerprint(rows),
        target_id=target["id"],
        target_name=_label(person, target),
        default_before=previous,
        default_before_name=_label(person, by_slug[previous]) if previous else "No active default",
        default_after=following,
        default_after_name=_label(person, by_slug[following]) if following else "No active default",
    )


def _enabled(person, inputs, *, room=None):
    return _prepare(person, inputs, enabled=inputs.enabled)


def _default(person, inputs, *, room=None):
    return _prepare(person, inputs, enabled=None)


def _bound_plan(store, inputs):
    rows = _rows(store)
    if _fingerprint(rows) != inputs.state_hash:
        return None
    plan = _plan(rows, inputs.slug, inputs.enabled)
    if (
        isinstance(plan, Refuse)
        or plan[0]["id"] != inputs.target_id
        or plan[1] != inputs.default_before
        or plan[2] != inputs.default_after
        or (inputs.operation == "default") != (inputs.enabled is None)
    ):
        return None
    return rows, plan[3]


def _precheck(person, inputs):
    # Dispatch already checks current authority inside its accounts transaction.
    # Reopening AccountStore here would contend with that same transaction.
    if not _authorized(person, fresh=False):
        return Refuse("Your access changed. Request a fresh review from an authorized administrator.")
    with AgentsStore() as store:
        store.conn.execute("BEGIN")
        if _bound_plan(store, inputs) is None:
            return Refuse("The agents changed since this card was prepared. Request a fresh card.")
    return None


def _preview(inputs):
    change = "Make default" if inputs.operation == "default" else ("Enable" if inputs.enabled else "Disable")
    fields = [
        ["Agent", inputs.target_name],
        ["Change", change],
        ["Default before", inputs.default_before_name],
        ["Default after", inputs.default_after_name],
    ]
    if inputs.default_before != inputs.default_after:
        fields.append(
            [
                "Routing",
                (
                    "No active default will remain; calls use the configured fallback."
                    if inputs.default_after is None
                    else "The default agent will change to " + inputs.default_after_name + "."
                ),
            ]
        )
    return fields


def _postcondition(store, before, desired):
    after = _rows(store)
    if {row["slug"] for row in after} != desired.keys():
        return False
    originals = {row["slug"]: row for row in before}
    for row in after:
        expected = dict(originals[row["slug"]])
        expected.update(desired[row["slug"]])
        # Only the normal writer's timestamp and the approved flags may change.
        expected.pop("updated_at", None)
        actual = dict(row)
        actual.pop("updated_at", None)
        if actual != expected:
            return False
    return True


def _execute(person, inputs):
    if not _authorized(person):
        return Refuse("Your access changed. Nothing was changed.")
    with AgentsStore() as store:
        prepared = _bound_plan(store, inputs)
        if prepared is None:
            return Refuse(
                "The agents changed since this card was prepared. Nothing was changed. Request a fresh card."
            )
        before, desired = prepared
        try:
            agent_writes.store_operation(
                store,
                "set_default" if inputs.operation == "default" else "set_active",
                inputs.slug,
                {} if inputs.operation == "default" else {"is_active": inputs.enabled},
                actor=actor_from_principal(person.on_behalf_of),
                approved_by=person.on_behalf_of.id,
                summary="Chat: "
                + ("default agent changed" if inputs.operation == "default" else "agent activation changed"),
                group_id=uuid4().hex,
                require_history=True,
                precondition=lambda: _authorized(person) and _bound_plan(store, inputs) is not None,
                postcondition=lambda: _postcondition(store, before, desired),
            )
        except agent_writes.ProposalTargetChanged:
            return Refuse(
                "The agents changed or the requested state could not be verified. Nothing was changed. Request a fresh card."
            )
    return (
        "The agent is now the default."
        if inputs.operation == "default"
        else "The agent was enabled." if inputs.enabled else "The agent was disabled."
    ) + " Recorded in Change History."


def actions():
    from services.chat_actions import Action

    return {
        "agent.set_enabled": Action(
            name="agent.set_enabled",
            title="Enable or disable an agent",
            risk="Changes whether this agent handles new calls. Disabling the default may promote another agent or leave no active default.",
            request_capability="config.approve",
            approve_capability="config.approve",
            inputs=EnabledInput,
            default_enabled=False,
            daily_ceiling=5,
            preview=_preview,
            precheck=_precheck,
            execute=_execute,
            prepare=_enabled,
            bound_inputs=BoundInput,
        ),
        "agent.set_default": Action(
            name="agent.set_default",
            title="Choose the default agent",
            risk="Changes which active agent handles calls that use the default route.",
            request_capability="config.approve",
            approve_capability="config.approve",
            inputs=AgentInput,
            default_enabled=False,
            daily_ceiling=5,
            preview=_preview,
            precheck=_precheck,
            execute=_execute,
            prepare=_default,
            bound_inputs=BoundInput,
        ),
    }

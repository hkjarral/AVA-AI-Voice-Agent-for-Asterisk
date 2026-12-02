"""Manage chat links from an operator's own session."""
from contextlib import closing, contextmanager
import sqlite3
import yaml
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Request, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from services import business_profile, bot_control, chat_channels, chat_intro, chat_links, chat_subscriptions, telegram_admin, whatsapp_service
from services.admin_state import AdminStateError
from services.principal import Principal, get_principal
from services.private_inputs import PrivateInputRoute
from services.route_policy import AUTHENTICATED, SESSION_APPROVAL, policy

router = APIRouter(route_class=PrivateInputRoute)
summary_router = APIRouter()
Channel = Literal["telegram", "slack", "whatsapp"]


class CodeInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    channel: Channel


class GroupInput(CodeInput):
    expected_epoch: int = Field(ge=1)
    group_id: str = Field(pattern=r"^[!-~]{1,200}$")
    audience: Literal["counts", "call_content"] = "counts"


class GroupAudience(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    audience: Literal["counts", "call_content"]


class GroupChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    audience: Literal["counts", "call_content"] | None = None
    reply_mode: Literal["always", "addressed"] | None = None


class GroupPause(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    paused: bool


CardField = Literal["time", "caller_number", "caller_name", "called_number", "agent", "duration",
                    "transfer_destination", "outcome", "summary", "tool_warning", "recording_link"]


class FeedLevel(CodeInput):
    level: Literal["every_call", "missed_failed", "digest_only"] | None = None
    announce_answered: bool | None = None
    card_fields: list[CardField] | None = Field(default=None, max_length=11)
    separate_live_messages: bool | None = None

    @model_validator(mode="after")
    def check_change(self):
        if self.model_fields_set <= {"channel"}:
            raise ValueError("Choose a level or a call-card option.")
        if self.card_fields is not None and len(set(self.card_fields)) != len(self.card_fields):
            raise ValueError("Repeated card field")
        return self


class LanguageChoice(CodeInput):
    language: str | None = Field(pattern=r"^[a-z]{2,3}(-[a-z0-9]{2,8})*$")


class TelegramCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    token: str = Field(pattern=r"^[0-9]{5,16}:[A-Za-z0-9_-]{20,128}$")


@contextmanager
def storage():
    try:
        yield
    except chat_links.Refused:
        raise HTTPException(403, "A named operator and a verified channel installation are required.") from None
    except chat_subscriptions.Conflict:
        raise HTTPException(409, "The subscription changed or delivery is in progress.") from None
    except chat_links.RateLimited:
        raise HTTPException(429, "Too many linking codes. Try again later.") from None
    except (AdminStateError, sqlite3.Error, OSError):
        raise HTTPException(503, "Chat link storage is unavailable.") from None


def own(principal: Principal = Depends(get_principal)):
    if principal.kind != "user" or principal.on_behalf_of is not None:
        raise HTTPException(403, "Use your own session.")
    return principal.id


def note_owner(owner: str = Depends(own)):
    if owner.startswith("legacy:"):
        raise HTTPException(403, "Sign in with your named operator account to manage saved notes.")
    return owner


@router.get("/me/notes")
@policy(AUTHENTICATED)
def my_notes(response: Response, owner: str = Depends(note_owner)):
    from services import chat_memory

    response.headers["Cache-Control"] = "no-store"
    with storage():
        return chat_memory.notes_for_account(owner)


@router.delete("/me/notes/{number}", status_code=204)
@policy(AUTHENTICATED)
def delete_my_note(number: int = Path(ge=1, le=2**63-1), owner: str = Depends(note_owner)):
    from services import chat_memory

    with storage():
        if not chat_memory.delete_account_note(owner, number):
            raise HTTPException(404, "Saved note unavailable.")


@router.post("/me/codes")
@policy(AUTHENTICATED)
def issue_code(body: CodeInput, response: Response, owner: str = Depends(own)):
    response.headers["Cache-Control"] = "no-store"
    with storage():
        return chat_links.issue(owner, body.channel)


@router.get("/me/links")
@policy(AUTHENTICATED)
def own_links(response: Response, include_readiness: bool = False, owner: str = Depends(own)):
    response.headers["Cache-Control"] = "no-store"
    with storage():
        return chat_links.list_links(owner, include_readiness=include_readiness)


def remove(link_id, owner=None):
    with storage():
        if not chat_links.remove_link(link_id, owner=owner):
            raise HTTPException(404, "Chat link unavailable.")


@router.delete("/me/links/{link_id}", status_code=204)
@policy(AUTHENTICATED)
def remove_own(link_id: str, owner: str = Depends(own)):
    remove(link_id, owner)


@router.get("/links")
@policy(SESSION_APPROVAL)
def all_links():
    from services import chat_actions
    with storage():
        # Optional: what each linked chat can propose right now, so People shows the per-person state.
        return [{**row, "chat_actions": chat_actions.link_titles(row)} for row in chat_links.list_links()]


@router.delete("/links/{link_id}", status_code=204)
@policy(SESSION_APPROVAL)
def remove_any(link_id: str):
    remove(link_id)


@router.get("/groups")
@policy(SESSION_APPROVAL)
def list_groups():
    with storage():
        return chat_links.groups()


@router.put("/groups/pause")
@policy(SESSION_APPROVAL)
def pause_groups(body: GroupPause, admin: str = Depends(own)):
    with storage():
        return chat_links.set_paused(body.paused, actor=admin)


@router.post("/groups/{channel}/{group_id}/allow")
@policy(SESSION_APPROVAL)
def allow_pending_group(channel: Channel, body: GroupAudience, group_id: str = Path(pattern=r"^[!-~]{1,200}$"),
                        admin: str = Depends(own)):
    with storage():
        row = chat_links.allow_pending(channel, group_id, owner=admin, audience=body.audience)
    if row is None:
        raise HTTPException(404, "Chat group unavailable.")
    return row


@router.patch("/groups/{channel}/{group_id}")
@policy(SESSION_APPROVAL)
def change_group(channel: Channel, body: GroupChange, group_id: str = Path(pattern=r"^[!-~]{1,200}$")):
    with storage():
        row = chat_links.change_group(channel, group_id, audience=body.audience, reply_mode=body.reply_mode)
    if row is None:
        raise HTTPException(404, "Chat group unavailable.")
    return row


@router.put("/groups", status_code=204)
@policy(SESSION_APPROVAL)
def allow_group(body: GroupInput, admin: str = Depends(own)):
    with storage():
        chat_links.allow_group(body.channel, body.group_id, owner=admin, audience=body.audience,
                               expected_epoch=body.expected_epoch)


@router.delete("/groups/{channel}/{group_id}", status_code=204)
@policy(SESSION_APPROVAL)
def remove_group(channel: Channel, group_id: str, expected_epoch: int):
    with storage():
        if not chat_links.remove_group(channel, group_id, expected_epoch=expected_epoch):
            raise HTTPException(404, "Chat group unavailable.")


@router.get("/bot")
@policy(SESSION_APPROVAL)
def bot_settings(admin: str = Depends(own)):
    with storage():
        return bot_control.public(admin)


@summary_router.post("/onboarding", status_code=204)
@policy(SESSION_APPROVAL)
def onboarding_progress(body: bot_control.Onboarding, admin: str = Depends(own)):
    with storage():
        bot_control.record_onboarding(body)


@summary_router.get("/summary")
@policy(SESSION_APPROVAL)
def bot_summary(request: Request, admin: str = Depends(own)):
    with storage():
        return bot_control.summary(verifier_started_ns=getattr(getattr(request.app.state, "chat_verifier", None), "_started_ns", 0))


@router.put("/bot")
@policy(SESSION_APPROVAL)
def update_bot(body: bot_control.Settings, admin: str = Depends(own)):
    with storage():
        try:
            return bot_control.configure(body.model_dump(exclude_unset=True), actor=admin, account_id=admin)
        except bot_control.Stale:
            raise HTTPException(409, "Bot settings have changed.") from None
        except ValueError:
            raise HTTPException(422, "Invalid bot settings.") from None


@router.post("/bot/telegram/check")
@policy(SESSION_APPROVAL)
async def check_telegram_token(body: TelegramCheck, response: Response, admin: str = Depends(own)):
    response.headers["Cache-Control"] = "no-store"
    return await telegram_admin.check(body.token)


@router.get("/bot/channels/slack/manifest")
@policy(SESSION_APPROVAL)
def slack_manifest(admin: str = Depends(own)):
    from services import slack_manifest

    return slack_manifest.manifest()


@router.put("/bot/channels/{channel}")
@policy(SESSION_APPROVAL)
def update_channel(channel: chat_channels.Channel, body: dict, admin: str = Depends(own)):
    with storage():
        try:
            if channel == "whatsapp":
                # The guided setup sends no address or key; the local service's are filled in here.
                with closing(chat_links._store()._connect()) as db:
                    body = whatsapp_service.fill_settings(body, chat_channels.public(db).get("whatsapp"))
            return chat_channels.configure(channel, body, actor=admin)
        except bot_control.Stale:
            raise HTTPException(409, "Channel settings have changed.") from None
        except ValueError:
            raise HTTPException(422, "Invalid channel settings.") from None


@router.get("/bot/channels/whatsapp/qr")
@policy(SESSION_APPROVAL)
def whatsapp_pairing_image(response: Response, admin: str = Depends(own)):
    response.headers["Cache-Control"] = "no-store"
    with storage():
        return chat_channels.pairing_image()


class RetryInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    enable_harness: bool = False


class RemoveInput(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    erase: bool = False


@router.post('/bot/remove')
@policy(SESSION_APPROVAL)
def remove_bot(body: RemoveInput, admin: str = Depends(own)):
    with storage():
        from services import account_audit
        store=chat_links._store()
        with store.transaction() as db:
            account_audit.enqueue(db,actor=admin,target='ava_bot',summary='Requested AVA Bot removal',
                changes=[{'path':'removal','before':'unchanged','after':'erase' if body.erase else 'keep'}])
        account_audit.deliver_after_write(store)
        try:
            return bot_control.remove_package(erase=body.erase)
        except bot_control.Stale:
            raise HTTPException(409,'An optional-service operation is already in progress.') from None
        except bot_control.PackageUnavailable:
            raise HTTPException(503,'Removal is incomplete. Retry the same choice to finish safely; retained Core history is unchanged.') from None


@router.post("/bot/retry")
@policy(SESSION_APPROVAL)
def retry_bot(body: RetryInput, admin: str = Depends(own)):
    with storage():
        try:
            if not body.enable_harness:
                return bot_control.start_install()
            status = bot_control.start_agent_install()
            from services import account_audit
            store = chat_links._store()
            with store.transaction() as db:
                account_audit.enqueue(db, actor=admin, target="ava_bot",
                                      summary="Requested AVA Bot agent lane activation",
                                      changes=[{"path": "agent_lane", "before": "unchanged", "after": status}])
            account_audit.deliver_after_write(store)
            return {"status": status}
        except bot_control.Stale:
            raise HTTPException(409,"Bot is running or an installation retry is in progress.") from None
        except bot_control.PackageUnavailable as failure:
            raise HTTPException(503, getattr(failure, "reading", None)
                                or "The optional bot package could not be started.") from None

def _own_principal(owner, channel):
    """The caller's own direct link on a channel, resolved as the bot would resolve it."""
    from contextlib import closing
    from services import chat_authority

    with closing(chat_links._store()._connect()) as db:
        row = db.execute("""SELECT l.external_id,i.generation,i.binding FROM chat_links l
            JOIN active_chat_installations i ON i.channel=l.channel AND i.binding=l.installation_binding
            WHERE l.account_id=? AND l.channel=? ORDER BY l.linked_at LIMIT 1""", (owner, channel)).fetchone()
    actor = row and chat_authority.resolve(channel, row["external_id"], generation=row["generation"],
                                           installation_binding=row["binding"])
    if not actor:
        raise HTTPException(404, "Chat link unavailable.")
    return actor


@router.put("/me/feed")
@policy(AUTHENTICATED)
def set_my_feed(body: FeedLevel, owner: str = Depends(own)):
    from services import chat_call_feed

    with storage():
        actor = _own_principal(owner, body.channel)
        try:
            return chat_call_feed.set_level(
                actor, body.level, announce_answered=body.announce_answered,
                card_fields=body.card_fields, separate_live_messages=body.separate_live_messages,
            )
        except chat_call_feed.Unavailable:
            raise HTTPException(409, "This chat cannot receive call cards now.") from None


@router.put("/me/language")
@policy(AUTHENTICATED)
def set_my_language(body: LanguageChoice, owner: str = Depends(own)):
    with storage():
        row = chat_links.set_language(owner, body.channel, body.language)
    if row is None:
        raise HTTPException(404, "Chat link unavailable.")
    return row


@router.get("/me/welcome-preview")
@policy(AUTHENTICATED)
async def welcome_preview(principal: Principal = Depends(get_principal)):
    own(principal)
    return {"text": await chat_intro.preview(principal)}


@router.get("/me/reports")
@policy(AUTHENTICATED)
def reports(owner: str = Depends(own)):
    with storage():
        return chat_subscriptions.mine(owner)


@router.post("/me/reports", status_code=201)
@policy(AUTHENTICATED)
def subscribe(body: chat_subscriptions.ReportInput, owner: str = Depends(own)):
    with storage():
        return chat_subscriptions.subscribe(owner, body)


@router.put("/me/reports/{handle}")
@policy(AUTHENTICATED)
def update_report(handle: str, body: chat_subscriptions.ReportChange, owner: str = Depends(own)):
    with storage():
        return chat_subscriptions.edit(owner, handle, body)


@router.delete("/me/reports/{handle}", status_code=204)
@policy(AUTHENTICATED)
def cancel_report(handle: str, version: int, owner: str = Depends(own)):
    with storage():
        chat_subscriptions.cancel(owner, handle, version)


@router.post("/me/reports/{handle}/send",status_code=204)
@policy(AUTHENTICATED)
def send_report(handle: str, owner: str = Depends(own)):
    with storage():
        chat_subscriptions.send_now(owner, handle)


class HeldContent(BaseModel):
    text: str = Field(min_length=1, max_length=4096)


@router.get("/me/reports/{handle}/content", response_model=HeldContent)
@policy(AUTHENTICATED)
async def held_report_content(handle: str, response: Response, principal: Principal = Depends(get_principal)):
    owner = own(principal)
    if not principal.has("calls.read"):
        raise HTTPException(403, "Call reporting permission is required.")
    response.headers["Cache-Control"] = "no-store"
    with storage():
        return await chat_subscriptions.held_content(owner, handle, session=principal)


class ApprovalSetting(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    expected: int = Field(ge=1, lt=2**63)
    enabled: bool


class ChatReviewGrant(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    link_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    id: str = Field(pattern=r"^[a-f0-9]{32}$")
    version: int = Field(ge=1, lt=2**63)
    content_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


def approval_admin(principal: Principal = Depends(get_principal)):
    from services.route_policy import permits

    if not permits(SESSION_APPROVAL, principal, ""):
        raise HTTPException(403, "An administrator session is required.")
    return principal


@router.get("/approval-settings")
@policy(SESSION_APPROVAL)
def approval_settings(principal: Principal = Depends(approval_admin)):
    from services import chat_approval_settings

    with storage():
        return chat_approval_settings.read()


@router.put("/approval-settings")
@policy(SESSION_APPROVAL)
def set_approval_settings(body: ApprovalSetting, principal: Principal = Depends(approval_admin)):
    from services import chat_approval_settings

    with storage():
        try:
            return chat_approval_settings.configure(body.enabled, expected=body.expected, actor=principal)
        except chat_approval_settings.Stale:
            raise HTTPException(409, "Chat approval settings changed. Refresh to review them.") from None


@router.post("/proposal-review", status_code=204)
@policy(SESSION_APPROVAL)
def make_review_available(body: ChatReviewGrant, principal: Principal = Depends(approval_admin)):
    from services import chat_approval

    with storage():
        if not chat_approval.allow_review_from_browser(
            principal, body.link_id, body.id, body.version, body.content_hash
        ):
            raise HTTPException(409, "The proposal or linked chat is unavailable.")


@router.get("/business-profile")
@policy(SESSION_APPROVAL)
def get_business_profile(response: Response, principal: Principal = Depends(approval_admin)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return business_profile.view(business_profile.read())
    except (OSError, ValueError, yaml.YAMLError):
        raise HTTPException(503, "The business profile could not be read. Check the local configuration.") from None


@router.put("/business-profile")
@policy(SESSION_APPROVAL)
def save_business_profile(body: business_profile.Edit, response: Response, background: BackgroundTasks,
                          principal: Principal = Depends(approval_admin)):
    from services.config_actor import actor_from_principal

    response.headers["Cache-Control"] = "no-store"
    try:
        saved = business_profile.update(body, actor=actor_from_principal(principal))
        # After the response and outside the configuration write; a rename failure never undoes the save.
        background.add_task(telegram_admin.sync_quietly)
        return saved
    except business_profile.Stale:
        raise HTTPException(409, "The business profile has changed. Load the saved profile before editing.") from None
    except business_profile.InvalidProfile:
        raise HTTPException(422, "Use business details without credentials. Check the business profile fields.") from None
    except (AdminStateError, OSError, sqlite3.Error, ValueError, yaml.YAMLError):
        raise HTTPException(503, "The business profile could not be saved. Reload the saved profile and try again.") from None

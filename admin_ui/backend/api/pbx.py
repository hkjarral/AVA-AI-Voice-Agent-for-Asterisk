"""Browser entry points for detection and reviewed Asterisk setup transactions."""
import asyncio
from pathlib import PurePosixPath
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator

from services import pbx_detect, pbx_journal, pbx_plan, pbx_setup
from services.principal import get_principal
from services.pbx_setup_runtime import Runtime
from services.admin_state import configured_state_dir
from services.route_policy import SESSION_APPROVAL, cap, policy

router = APIRouter()


class Empty(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Extension(Empty):
    number: str = Field(pattern=r"^[0-9]{1,16}$", strict=True)
    agent: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$", strict=True)


class PlanRequest(Empty):
    test_extension: Extension | None = None
    extension_target: str | None = Field(default=None, pattern=r"^(?:[A-Za-z0-9_-]{1,64}|system:call_ava)$")


class Confirmation(Empty):
    consent: StrictBool

    @field_validator("consent")
    @classmethod
    def confirmed(cls, consent):
        if not consent:
            raise ValueError("Confirm the reviewed operation.")
        return consent


class Apply(Confirmation):
    plan_id: str = Field(pattern="^[a-f0-9]{32}$")
    replace_edit: StrictBool = False


class Undo(Confirmation):
    expected_ownership: str = Field(pattern="^[a-f0-9]{64}$")


class Resolve(Empty):
    run_id: str = Field(pattern="^[a-f0-9]{32}$")


class Step(BaseModel):
    name: str
    outcome: Literal["running", "pass", "fail"]
    detail: str


class RecoveryFile(BaseModel):
    target: Literal["ari", "dialplan", "env"]
    path: str
    state: str
    preimage: str
    preimage_sha256: str = Field(pattern="^[a-f0-9]{64}$")
    commands: list[str]


class Recovery(BaseModel):
    commands: list[str] = Field(default_factory=list)
    instructions: str
    preimage_directory: str
    files: list[RecoveryFile]


class OpenRun(BaseModel):
    run_id: str = Field(pattern="^[a-f0-9]{32}$")
    state: str
    step: str
    started_at: str
    operation_active: bool | None = None
    steps: list[Step] = Field(default_factory=list)
    recovery: Recovery | None = None


class GuidedFile(BaseModel):
    path: str
    text: str
    instruction: str


class ManagedTarget(BaseModel):
    target: Literal["dialplan", "ari", "env"]
    path: str


class PublicTarget(pbx_detect.Target):
    # Existing ARI files can contain short passwords. Raw content fingerprints
    # stay internal to setup ownership/CAS checks, never in read-only status.
    sha256: str = Field(exclude=True)
    body_sha256: str | None = Field(default=None, exclude=True)


class PublicDetection(pbx_detect.Detection):
    targets: list[PublicTarget] = Field(default_factory=list)


class Status(BaseModel):
    journal_damaged: bool = False
    manual_recovery: Recovery | None = None
    detection: PublicDetection | None = None
    open_run: OpenRun | None = None
    guided_files: list[GuidedFile] = Field(default_factory=list)
    test_extensions: list[Extension] | None = None
    guided_credentials: str | None = None
    guided_phone_context: str | None = None
    undo_targets: list[ManagedTarget] = Field(default_factory=list)
    undo_proof: str | None = None


async def _guidance(detection, runtime, app):
    directory = PurePosixPath(detection.config_dir or ".")
    body, _ = pbx_plan.generated_dialplan(await runtime.agents(), app)
    rows = [GuidedFile(path=str(directory/"extensions_custom.conf"), text=body,
                       instruction="Check for existing contexts with the same names before adding these routes in your PBX configuration directory.")]
    included = {target.target for target in detection.targets if target.include_chain}
    if not detection.already_connected:
        rows.append(GuidedFile(path=str(directory/"ari_additional_custom.conf"),
                               text="; [ava]\n; type=user\n; read_only=no\n; Set a long random password here in your protected PBX editor.",
                               instruction="Create a unique read-write ARI login on the PBX. These comments describe its shape. Use the FreePBX administration interface where available."))
    if detection.flavour != "freepbx" and "dialplan" not in included:
        rows.append(GuidedFile(path=str(directory/"extensions.conf"), text='#include "extensions_custom.conf"',
                               instruction="On plain Asterisk only, add this include if missing. On FreePBX, use its existing custom-file include."))
    if detection.flavour != "freepbx" and "ari" not in included and not detection.already_connected:
        rows.append(GuidedFile(path=str(directory/"ari.conf"), text='#include "ari_additional_custom.conf"',
                               instruction="On plain Asterisk only, include your custom ARI users file once. On FreePBX, manage ARI users through its administration interface."))
    return rows


def _ownership_snapshot():
    owned = pbx_setup._ownership() if configured_state_dir() is not None else {}
    rows = [ManagedTarget(target=kind, path=meta["path"]) for kind, (_, meta) in sorted(owned.items())]
    return rows, pbx_setup.ownership_proof(owned) if owned else None


async def _damaged_status(exc, include_recovery):
    recovery = await asyncio.to_thread(pbx_journal.manual_recovery, exc.run_id) if include_recovery else None
    return Status(journal_damaged=True, manual_recovery=recovery)


async def status_snapshot(*, include_recovery=False):
    try:
        current = await asyncio.to_thread(pbx_journal.open_run)
        if current:
            public = OpenRun.model_validate({k: v for k, v in current.items() if k != "recovery"})
            if public.state in ("running", "rolling_back"):
                public.operation_active = await asyncio.to_thread(pbx_journal.operation_active)
            if include_recovery and public.state == "rollback_failed":
                row = await asyncio.to_thread(pbx_journal.get, public.run_id)
                if row["state"] == "rollback_failed" and row.get("recovery"):
                    public.recovery = Recovery.model_validate(row["recovery"])
            return Status(open_run=public)
    except pbx_journal.DamagedJournal as exc:
        return await _damaged_status(exc, include_recovery)
    except Exception:
        raise HTTPException(503, "The Asterisk setup journal could not be verified.") from None
    detection = await pbx_detect.detect()
    try:
        undo_targets, proof = await asyncio.to_thread(_ownership_snapshot)
        public = PublicDetection.model_validate(detection.model_dump(exclude={"already_connected"}))
        status = Status(detection=public, undo_targets=undo_targets, undo_proof=proof)
        if detection.mode == "automatic":
            status.test_extensions = await pbx_setup.installed_extensions(detection, Runtime())
        if detection.mode in ("guided_same_host", "guided_remote"):
            runtime = Runtime()
            app = await runtime.app()
            from pbx_helper.extensions import phone_context
            status.guided_phone_context = phone_context(app)
            status.guided_files = await _guidance(detection, runtime, app)
            if not detection.already_connected:
                status.guided_credentials = (f"Create a dedicated read-write ARI login for Stasis application {app} using your PBX administration interface "
                                             "or protected ARI configuration. Save those credentials in Asterisk connection settings, then verify.")
        return status
    except pbx_journal.DamagedJournal as exc:
        return await _damaged_status(exc, include_recovery)
    except Exception:
        raise HTTPException(503, "Asterisk setup details could not be verified.") from None


@router.get("/detect", response_model=Status)
@policy(cap("config.read"))
async def detect(principal=Depends(get_principal)):
    return await status_snapshot(include_recovery=principal.kind == "user" and principal.is_admin
                                 and principal.on_behalf_of is None)


@router.post("/plan", response_model=pbx_setup.PreviewResult)
@policy(SESSION_APPROVAL)
async def plan(body: PlanRequest, principal=Depends(get_principal)):
    try:
        if await asyncio.to_thread(pbx_journal.open_run):
            raise HTTPException(409, "Finish the open setup operation before creating a plan.")
        return await pbx_setup.preview(principal, **body.model_dump(exclude_unset=True))
    except pbx_setup.Refused as exc:
        if str(exc).startswith("extension_"):
            raise HTTPException(409, "The extension is occupied or could not be verified in the loaded internal dialplan.") from None
        raise HTTPException(409, "Automatic setup could not verify the plan. Run detection again.") from None
    except pbx_plan.PlanError:
        raise HTTPException(409, "Automatic setup could not verify the plan. Run detection again.") from None
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Asterisk setup data is unavailable.") from None


@router.post("/apply", response_model=pbx_setup.RunResult)
@policy(SESSION_APPROVAL)
async def apply(body: Apply, principal=Depends(get_principal)):
    return await pbx_setup.apply(body.plan_id, principal, consent=body.consent, replace_edit=body.replace_edit)


@router.post("/resolve", response_model=pbx_setup.RunResult)
@policy(SESSION_APPROVAL)
async def resolve(body: Resolve, principal=Depends(get_principal)):
    return await pbx_setup.resolve(body.run_id, principal)


@router.post("/undo", response_model=pbx_setup.RunResult)
@policy(SESSION_APPROVAL)
async def undo(body: Undo, principal=Depends(get_principal)):
    return await pbx_setup.undo(principal, expected_ownership=body.expected_ownership)

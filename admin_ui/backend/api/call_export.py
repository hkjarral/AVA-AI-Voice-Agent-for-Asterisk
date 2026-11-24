"""Authenticated System controls for the call-history reporting database."""
import asyncio
from datetime import datetime
import json
import uuid
from typing import Annotated, Literal

from dotenv import dotenv_values
from fastapi import APIRouter, HTTPException, Request
import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import settings
from services.private_inputs import PrivateInputRoute
from src.core.call_export_worker import export_settings

router = APIRouter(prefix="/export", route_class=PrivateInputRoute)


class PrivacyProgress(BaseModel):
    enqueued: int = Field(ge=0)
    initial_count: int | None = Field(ge=0)
    scanning: bool


class ExportStatus(BaseModel):
    enabled: bool
    ready: bool
    backlog: int = Field(ge=0)
    oldest_enqueued_at: float | None = None
    last_success_at: float | None = None
    last_error: str | None = None
    last_error_at: float | None = None
    last_gap_at: float | None = None
    gap_since_ts: float | None = None
    gap_until_ts: float | None = None
    privacy_reexport: PrivacyProgress | None = None
    quarantine_errors: dict[Literal["InvalidRecord", "IntegrityError", "DataError"],
                            Annotated[int, Field(ge=0)]] = Field(default_factory=dict)


class RangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    since: str
    until: str


class BackfillResult(BaseModel):
    enqueued: int = Field(ge=0, strict=True)


async def _call_export_engine(path, data=None):
    from api.system import _configured_ai_engine_health_port, _get_health_api_token

    # Both Compose services use host networking. Keep this credential on the
    # loopback origin and disable HTTP proxies and redirects for this request.
    url = f"http://127.0.0.1:{_configured_ai_engine_health_port()}/export/{path}"
    token = _get_health_api_token()
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=110 if data else 5) as client:
            response = (await client.get(url, headers=headers) if data is None
                        else await client.post(url, headers=headers, json=data))
        if response.status_code == 409:
            raise HTTPException(409, "Enable call export and apply the settings before queuing a date range")
        if response.status_code != 200:
            raise HTTPException(503, "Call export is unavailable from the AI Engine")
        return response.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, "Call export is unavailable from the AI Engine") from None


@router.get("/status", response_model=ExportStatus)
async def get_export_status():
    try:
        state = ExportStatus.model_validate(await _call_export_engine("status"))
    except ValidationError:
        raise HTTPException(503, "AI Engine export status is unavailable") from None
    if state.last_error:
        state.last_error = "Export failed. Check the saved settings and database connection."
    return state


def _probe_call_export(options):
    from src.core.call_export import CallExporter

    # A probe has its own disposable installation namespace and never reads call history.
    exporter = CallExporter(install_id=f"probe-{uuid.uuid4().hex}", **options)
    try:
        return exporter.check()
    finally:
        exporter.close()


@router.post("/test")
async def test_export_database(request: Request):
    body = await request.body()
    try:
        if request.query_params or (body and json.loads(body) != {}):
            raise ValueError
    except (ValueError, UnicodeError):
        raise HTTPException(422, "This test uses the saved settings only") from None
    try:
        options = export_settings(dotenv_values(settings.ENV_PATH))
        return await asyncio.to_thread(_probe_call_export, options)
    except ValueError:
        raise HTTPException(400, "Check the saved export database URL, table prefix and privacy settings") from None
    except Exception:
        raise HTTPException(503, "The saved export connection could not be tested") from None


@router.post("/backfill", response_model=BackfillResult)
async def backfill_export(body: RangeRequest):
    try:
        since, until = (datetime.fromisoformat(value.replace("Z", "+00:00")) for value in (body.since, body.until))
        if since.tzinfo is None or until.tzinfo is None or since >= until:
            raise ValueError
    except (OverflowError, ValueError):
        raise HTTPException(422, "Supply an increasing date range with an explicit time zone") from None
    try:
        return BackfillResult.model_validate(await _call_export_engine("backfill", body.model_dump()))
    except ValidationError:
        raise HTTPException(503, "AI Engine backfill result is unavailable") from None

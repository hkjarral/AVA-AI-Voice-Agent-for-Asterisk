from fastapi import FastAPI, Depends
from services.route_policy import ADMIN, PUBLIC, enforce, policy, router_policy
from fastapi.middleware.cors import CORSMiddleware
from services.frontend_static import mount_frontend
import settings
from dotenv import load_dotenv
import os
import logging
import secrets
import sqlite3
from pathlib import Path
import shutil


def _ensure_outbound_prompt_assets() -> None:
    """
    Install shipped outbound prompt assets into the runtime media directory.

    This keeps "out of the box" campaigns functional without requiring the user to upload
    consent/voicemail recordings before first use.
    """
    try:
        project_root = (os.getenv("PROJECT_ROOT") or "/app/project").strip() or "/app/project"
        src_dir = Path(project_root) / "assets" / "outbound_prompts" / "en-US"
        if not src_dir.exists():
            return

        media_dir = Path(os.getenv("AAVA_MEDIA_DIR") or "/mnt/asterisk_media/ai-generated")
        try:
            media_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass

        mapping = {
            "aava-phone-enter.ulaw": "aava-phone-enter.ulaw",
            "aava-phone-refused.ulaw": "aava-phone-refused.ulaw",
            "aava-consent-default.ulaw": "aava-consent-default.ulaw",
            "aava-voicemail-default.ulaw": "aava-voicemail-default.ulaw",
        }
        for src_name, dst_name in mapping.items():
            src = src_dir / src_name
            dst = media_dir / dst_name
            if not src.exists():
                continue
            if dst.exists() and dst.stat().st_size == src.stat().st_size:
                continue
            try:
                data = src.read_bytes()
                dst.write_bytes(data)
            except Exception:
                continue
    except Exception:
        # Never block Admin UI startup for this.
        pass

# Load environment variables (wizard will create .env from .env.example on first Next click)
load_dotenv(settings.ENV_PATH)

# NOTE: DB permission alignment is handled by install/preflight steps (host-side),
# keeping runtime code minimal and CI security scanners happy.
_ensure_outbound_prompt_assets()

def _cleanup_orphaned_model_downloads() -> None:
    """
    Clean up orphaned .part files and .extract_* directories in the local AI models directory
    that may have been left behind by interrupted downloads/extractions.
    """
    try:
        models_dir = Path(os.getenv("AAVA_MODELS_DIR") or "/mnt/asterisk_models")
        if not models_dir.exists():
            return
        
        cleaned_up = 0
        
        # Clean up files matching *.part
        for part_file in models_dir.rglob("*.part"):
            try:
                if part_file.is_file():
                    part_file.unlink()
                    cleaned_up += 1
            except Exception:
                pass
                
        # Clean up directories matching .extract_*
        for root, dirs, files in os.walk(models_dir):
            for d in list(dirs):  # Use list to safely modify while iterating
                if d.startswith(".extract_"):
                    extract_path = Path(root) / d
                    try:
                        shutil.rmtree(extract_path)
                        cleaned_up += 1
                        dirs.remove(d) # Remove to prevent os.walk from entering it
                    except Exception:
                        pass
        
        if cleaned_up > 0:
            logging.getLogger(__name__).info("Cleaned up %d orphaned model download temp file(s)/dir(s).", cleaned_up)
            
    except Exception as e:
        logging.getLogger(__name__).warning("Failed to clean up orphaned model downloads: %s", e)

_cleanup_orphaned_model_downloads()

# SECURITY: Admin UI binds to 0.0.0.0 by default (DX-first).
# If JWT_SECRET is missing/placeholder, generate an ephemeral secret so tokens
# aren't signed with a known insecure key. Scripts (preflight/install) should
# persist a strong JWT_SECRET into .env for stable restarts.
_uvicorn_host = os.getenv("UVICORN_HOST", "0.0.0.0")
_is_remote_bind = _uvicorn_host not in ("127.0.0.1", "localhost", "::1")
_placeholder_secrets = {"", "change-me-please", "changeme"}
_raw_jwt_secret = (os.getenv("JWT_SECRET", "") or "").strip()

if _is_remote_bind and _raw_jwt_secret in _placeholder_secrets:
    os.environ["JWT_SECRET"] = secrets.token_hex(32)
    logging.getLogger(__name__).warning(
        "JWT_SECRET is missing/placeholder while Admin UI is remote-accessible on %s. "
        "Generated an ephemeral JWT_SECRET for this process. For production, set a strong "
        "JWT_SECRET in .env and restrict port 3003 (firewall/VPN/reverse proxy).",
        _uvicorn_host,
    )

from api import agent_test, changes, config, system, live_status, wizard, logs, local_ai, ollama, mcp, calls, outbound, vicidial, tools, docs, custom_models, agents, support, pushover, speech  # noqa: E402
import auth  # noqa: E402
from agents_store import AgentsStore  # noqa: E402
from src import __version__  # noqa: E402

# Allow disabling API docs in production for security hardening
_enable_api_docs = os.getenv("ENABLE_API_DOCS", "true").lower() in ("1", "true", "yes")

from contextlib import asynccontextmanager
import asyncio


@asynccontextmanager
async def _lifespan(_app):
    from src.core.admin_request_auth import AdminRequestVerifier, PHONE_PUBLIC_KEY
    _app.state.phone_verifier = AdminRequestVerifier(PHONE_PUBLIC_KEY)
    from services.admin_state import validate_admin_state
    directory = await asyncio.to_thread(validate_admin_state)
    if directory is not None:
        from services.admin_state_migration import migrate_admin_state
        await asyncio.to_thread(migrate_admin_state, directory)
        from services.call_ava import initialize as initialize_call_ava
        await asyncio.to_thread(initialize_call_ava)
        from services.pbx_journal import mark_interrupted
        try:
            await asyncio.to_thread(mark_interrupted)
        except Exception:
            logging.getLogger(__name__).warning("Asterisk setup recovery journal is unavailable")
    from services.engine_pairing import ensure_pairing
    pairing = await asyncio.to_thread(ensure_pairing)
    if pairing != "paired":
        logging.getLogger(__name__).warning("Admin-to-engine request signing is unavailable")
    await asyncio.to_thread(_upgrade_existing_agent_store)
    from services.config_writers import refresh_history
    await asyncio.to_thread(refresh_history, startup=True)
    from migrations.m4_agent_text import run_pending
    await asyncio.to_thread(run_pending)
    await asyncio.to_thread(auth.remember_recovery_versions)
    from services.service_identities import ensure_service_token
    try:
        await asyncio.to_thread(ensure_service_token, "assistant")
    except (OSError, sqlite3.Error):
        logging.getLogger(__name__).warning("Could not provision local assistant credential")
    from services.alerts import background
    from services.knowledge_startup import background as knowledge_background
    from services.token_reads import retention
    from services.chat_actions import maintenance
    from services.agent_routing import maintenance as agent_maintenance
    from services.connection_check import stop_cached_checks
    from services.pbx_audio import resume_observing_test, stop_observing_tests
    await resume_observing_test()
    async with background(), retention(), maintenance(), agent_maintenance(), knowledge_background():
        try:
            yield
        finally:
            await asyncio.gather(stop_cached_checks(), stop_observing_tests())



app = FastAPI(
    lifespan=_lifespan,
    dependencies=[Depends(enforce)],
    title="Asterisk AI Voice Agent Admin API",
    description="""
REST API for managing the Asterisk AI Voice Agent system.

## Authentication
Most endpoints require JWT authentication. Obtain a token via `POST /api/auth/login`.

## API Groups

| Group | Description |
|-------|-------------|
| **auth** | Login, password management, user info |
| **config** | YAML configuration, environment variables, provider settings |
| **system** | Container management, health checks, updates, ARI testing |
| **wizard** | Setup wizard, local AI model management |
| **local-ai** | Local AI server model switching, backends, capabilities |
| **calls** | Call history, transcripts, statistics, export |
| **outbound** | Campaign management, leads, recordings |
| **tools** | Tool catalog, HTTP tool testing, email templates |
| **logs** | Container logs and structured log events |
| **mcp** | MCP server status and testing (proxied from AI Engine) |
| **ollama** | Ollama connection testing and model listing |
| **documentation** | In-app documentation browser |

## Related Services

| Service | Endpoints |
|---------|-----------|
| **AI Engine Health Server** (port 15000) | `/health`, `/metrics`, `/live`, `/ready`, `/reload` |
""",
    version=__version__,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    openapi_tags=[
        {"name": "auth", "description": "Authentication and user management"},
        {"name": "config", "description": "Configuration management (YAML, .env, providers)"},
        {"name": "system", "description": "System operations, containers, updates, health"},
        {"name": "wizard", "description": "Setup wizard and local AI model downloads"},
        {"name": "local-ai", "description": "Local AI server management"},
        {"name": "agents", "description": "Agents (v7) — CRUD, per-agent stats, dialplan snippets, templates, and YAML→DB migration status"},
        {"name": "calls", "description": "Call history and analytics"},
        {"name": "outbound", "description": "Outbound campaigns and lead management"},
        {"name": "tools", "description": "Tool catalog, HTTP tool testing, and managed HTTP/webhook tool CRUD"},
        {"name": "logs", "description": "Container logs and events"},
        {"name": "mcp", "description": "MCP server status (proxied from AI Engine)"},
        {"name": "ollama", "description": "Ollama integration testing"},
        {"name": "documentation", "description": "In-app documentation browser"},
        {"name": "custom-models", "description": "Community-contributed model entries (off by default)"},
    ],
)

# Initialize users — generate a random one-time password on first run.
_first_run_pw = auth.ensure_default_user()
if _first_run_pw:
    _log = logging.getLogger(__name__)
    _log.warning("=" * 60)
    _log.warning("ONE-TIME ADMIN PASSWORD (username: admin) — change at first login")
    _log.warning("Password: %s", _first_run_pw)
    _log.warning(
        "Also saved to root-only file: %s", auth.FIRST_RUN_PASSWORD_PATH
    )
    _log.warning(
        "If these logs are rotated/forwarded away, read the file above (host: ./config/.first-run-password)."
    )
    _log.warning("=" * 60)

# Warn if JWT_SECRET isn't set (localhost-only is okay for dev)
if getattr(auth, "USING_PLACEHOLDER_SECRET", False):
    logging.getLogger(__name__).warning(
        "JWT_SECRET is missing/placeholder; Admin UI is using an insecure secret. "
        "Set JWT_SECRET in .env for production (recommended: openssl rand -hex 32)."
    )

# The engine owns the one-time, atomic legacy Context import in v7.4.0. Keeping
# Context import out of Admin UI startup avoids a race where two services import
# the same empty store with different validation and promotion semantics. For an
# existing store only, run the additive schema initializer and the explicit,
# one-time legacy resource-policy promotion before the first authenticated API
# visit. Ordinary API store construction never scans or mutates Agent rows, and
# Agent CRUD returns 409 while legacy Contexts exist but the store is still empty.
app.state.agents_migration_result = None


def _upgrade_existing_agent_store():
    existing_db = os.path.abspath(os.getenv("AGENTS_DB_PATH", "/app/data/operator/agents.db"))
    if not os.path.exists(existing_db):
        return
    try:
        store = AgentsStore(db_path=existing_db)
        try:
            upgraded = store.upgrade_legacy_resource_policies()
        finally:
            store.close()
        logging.getLogger(__name__).info(
            "Existing Agent store schema is current: %s (resource policies upgraded: %s)", existing_db, upgraded,
        )
    except Exception as exc:
        logging.getLogger(__name__).error("Existing Agent store schema upgrade failed: %s", exc)


# Configure CORS
def _parse_cors_origins() -> list[str]:
    raw = (settings.get_setting("ADMIN_UI_CORS_ORIGINS", "") or "").strip()
    if not raw:
        # Safe-ish local defaults.
        return ["http://localhost:3003", "http://127.0.0.1:3003"]
    if raw == "*":
        return ["*"]
    # Comma-separated list
    return [o.strip() for o in raw.split(",") if o.strip()]


cors_origins = _parse_cors_origins()
cors_allow_credentials = "*" not in cors_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=cors_allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)

from api import agent_audio_test, mcp_server, phone_boundary, phone_pairing
from services.agent_boundary import AgentBoundary
from services.chat_boundary import ChatBoundary
agent_audio_test.register(app)
app.add_middleware(mcp_server.MCPBoundary)
app.add_middleware(phone_boundary.PhoneBoundary)
app.add_middleware(ChatBoundary)
app.add_middleware(AgentBoundary)


def include_admin_router(router, **kwargs):
    router_policy(router, ADMIN)
    app.include_router(router, **kwargs)


if _enable_api_docs:
    from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html, get_swagger_ui_oauth2_redirect_html

    @app.get("/openapi.json", include_in_schema=False)
    @policy(ADMIN)
    def admin_schema():
        return app.openapi()

    @app.get("/docs", include_in_schema=False)
    @policy(ADMIN)
    def admin_docs():
        return get_swagger_ui_html(openapi_url="/openapi.json", title="Admin API", oauth2_redirect_url="/docs/oauth2-redirect")

    @app.get("/docs/oauth2-redirect", include_in_schema=False)
    @policy(ADMIN)
    def admin_docs_redirect():
        return get_swagger_ui_oauth2_redirect_html()

    @app.get("/redoc", include_in_schema=False)
    @policy(ADMIN)
    def admin_redoc():
        return get_redoc_html(openapi_url="/openapi.json", title="Admin API")


# Include routers
# Public routes
from api import (
    agent_gateway, assistant, assistant_activity, call_ava, chat, chat_actions, chat_alerts, chat_calling,
    chat_gateway, chat_phone_lines, engine_pairing, frogman, knowledge, pbx, pbx_audio,
    pbx_catalog, proposals, users, v1, chat_whatsapp, host_network,
)
from services.principal import get_principal
include_admin_router(auth.router, prefix="/api/auth", tags=["auth"])
include_admin_router(pbx_audio.router, prefix="/api/pbx", tags=["Asterisk diagnostics"])
include_admin_router(pbx_catalog.router, prefix="/api/pbx", tags=["Asterisk diagnostics"])
include_admin_router(frogman.router, prefix="/api/frogman", tags=["Frogman discovery"])
include_admin_router(pbx.router, prefix="/api/pbx", tags=["Asterisk setup"])
include_admin_router(engine_pairing.router, prefix="/api/system", tags=["system"])
include_admin_router(host_network.router, prefix="/api/system", tags=["system"])
include_admin_router(chat_gateway.router, tags=["chat"])
include_admin_router(agent_gateway.router, tags=["agent"])
include_admin_router(proposals.chat_router,tags=["chat"])
include_admin_router(chat.router, prefix="/api/chat", tags=["chat"])
include_admin_router(chat.summary_router, prefix="/api/ava-bot", tags=["chat"])
include_admin_router(chat_actions.router, prefix="/api/chat", tags=["chat"])
include_admin_router(chat_calling.router, prefix="/api/chat", tags=["chat"])
include_admin_router(chat_alerts.router, prefix="/api/chat", tags=["chat"])
include_admin_router(chat_phone_lines.router, prefix="/api/chat", tags=["chat"])
include_admin_router(chat_whatsapp.router, prefix="/api/chat", tags=["chat"])
include_admin_router(assistant_activity.router, prefix="/api/chat", tags=["chat"])
include_admin_router(users.router, prefix="/api/users", tags=["users"])
include_admin_router(assistant.create_tool_router(get_principal), tags=["assistant"])
include_admin_router(knowledge.router, prefix="/api/knowledge", tags=["knowledge"])
include_admin_router(assistant.ask_router, tags=["assistant"])
include_admin_router(proposals.router, prefix="/api", tags=["assistant"])
include_admin_router(mcp_server.router, tags=["mcp"])
include_admin_router(phone_boundary.router, tags=["engine-phone"])
include_admin_router(phone_pairing.router, prefix="/api/system", tags=["system"])
include_admin_router(call_ava.router, prefix="/api/call-ava", tags=["system"])
include_admin_router(v1.router, prefix="/api/v1", tags=["v1"])
include_admin_router(speech.router)
from api import upgrade_first_start
include_admin_router(upgrade_first_start.router, prefix="/api/system", tags=["system"])
from api import upgrade_prep as upgrade_prep_api
include_admin_router(upgrade_prep_api.router, prefix="/api/upgrade-prep", tags=["preparation"])

# Protected routes
include_admin_router(changes.router, prefix="/api/changes", tags=["changes"])
include_admin_router(config.router, prefix="/api/config", tags=["config"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(system.router, prefix="/api/system", tags=["system"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(live_status.publish_router, prefix="/api/system", tags=["system"])
from api import alerts as home_alerts
include_admin_router(home_alerts.router, prefix="/api", tags=["home"])
from api import notices, ui_preferences
include_admin_router(ui_preferences.router, prefix="/api", tags=["home"])
include_admin_router(notices.router, prefix="/api", tags=["home"])
from api import setup_summary
include_admin_router(setup_summary.router, prefix="/api", tags=["wizard"])
include_admin_router(live_status.router, prefix="/api/system", tags=["system"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(wizard.router, prefix="/api/wizard", tags=["wizard"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(logs.router, prefix="/api/logs", tags=["logs"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(local_ai.router, prefix="/api/local-ai", tags=["local-ai"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(mcp.router, dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(ollama.router, tags=["ollama"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(calls.router, prefix="/api", tags=["calls"], dependencies=[Depends(auth.config_actor_dependency)])
from api import live_transcript
include_admin_router(live_transcript.router, prefix="/api", tags=["calls"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(outbound.router, prefix="/api", tags=["outbound"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(vicidial.router, prefix="/api", tags=["outbound"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(pushover.router, prefix="/api/pushover", tags=["pushover"], dependencies=[Depends(auth.config_actor_dependency)])
from api import calendly
include_admin_router(calendly.router, prefix="/api/calendly", tags=["calendly"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(tools.router, prefix="/api/tools", tags=["tools"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(docs.router, tags=["documentation"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(custom_models.router, prefix="/api/custom-models", tags=["custom-models"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(agent_test.router, prefix="/api", tags=["agents"])
include_admin_router(agents.router, prefix="/api", tags=["agents"], dependencies=[Depends(auth.config_actor_dependency)])
include_admin_router(support.router, prefix="/api", tags=["support"], dependencies=[Depends(auth.config_actor_dependency)])

@app.get("/health")
@policy(PUBLIC)
async def health_check():
    return {"status": "healthy"}

mount_frontend(app, Path(__file__).parent / "static")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True,
                http="services.proxy_peer:PeerAwareHTTPProtocol", ws_max_size=agent_audio_test.START_BYTES,
                forwarded_allow_ips=os.getenv("AAVA_TRUSTED_PROXIES") or None)

"""Setup page summary cards assembled from the existing checks. A check that fails leaves only its card null."""
import asyncio

from fastapi import APIRouter, Depends

from services.principal import Principal, get_principal

router = APIRouter()

_TIMEOUT = 6.0


async def _asterisk():
    from api import system
    live = (await system.asterisk_status())["live"]
    return {"connected": live.get("ari_reachable") is True, "version": live.get("asterisk_version") or None}


async def _engine():
    from api import system
    health, release = await asyncio.gather(system.get_system_health(), asyncio.to_thread(system._running_release))
    version = release.get("version")
    return {"healthy": health["ai_engine"].get("status") == "connected",
            "version": version if version and version != "unknown" else None}


async def _providers(principal):
    from api import calls
    from services import onboarding
    config, health = await asyncio.gather(asyncio.to_thread(onboarding.effective_config),
                                          calls.get_providers_health(principal))
    providers = {key: value for key, value in (config.get("providers") or {}).items() if isinstance(value, dict)}
    # Same counts as the Providers page header.
    failing = [key for key in providers
               if getattr(health.providers.get(key.lower()), "status", None) in ("error", "degraded")]
    return {"configured": len(providers),
            "enabled": sum(value.get("enabled") is not False for value in providers.values()),
            "failing": len(failing)}


async def _readiness():
    from api import wizard
    from services import connection_check
    engine, report = await asyncio.gather(wizard._probe_engine_readiness(), connection_check.report())
    return {"ready": engine.get("ready") is True, "failing_checks": sum(check.status == "fail" for check in report.checks)}


async def _card(probe):
    try:
        return await asyncio.wait_for(probe, timeout=_TIMEOUT)
    except Exception:
        return None


@router.get("/setup/summary")
async def setup_summary(principal: Principal = Depends(get_principal)):
    asterisk, engine, providers, readiness = await asyncio.gather(
        _card(_asterisk()), _card(_engine()), _card(_providers(principal)), _card(_readiness()))
    return {"asterisk": asterisk, "engine": engine, "providers": providers, "readiness": readiness}

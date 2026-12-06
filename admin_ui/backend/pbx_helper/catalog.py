"""Closed reviewed display forms and bounded, non-identifying projections."""

import re
from . import ctl

COMMANDS = {
    "applications": ctl.Command.APPLICATIONS,
    "application": ctl.Command.APPLICATIONS,
    "bridges": ctl.Command.BRIDGES,
    "bridge_technologies": ctl.Command.BRIDGE_TECHNOLOGIES,
    "taskprocessors": ctl.Command.TASKPROCESSORS,
    "taskprocessor_alerts": ctl.Command.TASKPROCESSOR_ALERTS,
    "modules": ctl.Command.MODULES,
    "module": ctl.Command.MODULE_EXACT,
    "codecs": ctl.Command.CODECS,
    "codecs_audio": ctl.Command.CODECS_AUDIO,
    "codecs_video": ctl.Command.CODECS_VIDEO,
    "codecs_image": ctl.Command.CODECS_IMAGE,
    "codecs_text": ctl.Command.CODECS_TEXT,
    "channeltypes": ctl.Command.CHANNELTYPES,
    "file_formats": ctl.Command.FILE_FORMATS,
    "image_formats": ctl.Command.IMAGE_FORMATS,
    "pjsip_version": ctl.Command.PJSIP_VERSION,
    "version": ctl.Command.VERSION,
    "uptime_seconds": ctl.Command.UPTIME_SECONDS,
    "calls": ctl.Command.CALLS,
    "calls_uptime": ctl.Command.CALLS_UPTIME,
    "calls_uptime_seconds": ctl.Command.CALLS_UPTIME_SECONDS,
    "queue": ctl.Command.MEMBER_QUEUE_SHOW,
    "queues": ctl.Command.QUEUES,
    "endpoints": ctl.Command.ENDPOINTS,
    "contacts": ctl.Command.CONTACTS,
    "uptime": ctl.Command.UPTIME,
    "channels": ctl.Command.CHANNELS,
    "pjsip_module": ctl.Command.PJSIP_MODULE,
}


GROUP_FOR = {
    key: (
        "queues"
        if key == "queue"
        else (
            "uptime"
            if key == "uptime_seconds"
            else "channels" if key.startswith("calls") else key
        )
    )
    for key in COMMANDS
}

GROUP_FOR.update(
    {
        key: "media_inventory"
        for key in COMMANDS
        if key.startswith("codecs")
        or key in {"channeltypes", "file_formats", "image_formats"}
    }
)
GROUP_FOR["installed_display"] = "installed_display"
GROUP_FOR["pjsip_version"] = "version"

GROUP_FOR["module"] = "modules"
GROUP_FOR["application"] = "applications"
GROUP_FOR.update({"bridges": "bridge_inventory", "bridge_technologies": "bridge_inventory"})
GROUP_FOR.update({"taskprocessors": "workload", "taskprocessor_alerts": "workload"})


class Refused(ValueError):
    pass


def resolve(text):
    if (
        type(text) is not str
        or len(text) > 128
        or not re.fullmatch(r"[A-Za-z0-9_. ]+", text)
    ):
        raise Refused("invalid_input")
    normalized = " ".join(text.lower().split())
    sensitive = (
        "ari show user",
        "manager show user",
        "pjsip show auth",
        "database ",
        "sip show peer",
        "sip show user",
        "iax2 show peer",
        "iax2 show user",
        "dundi show peer",
        "ooh323 show",
        "voicemail show user",
        "dialplan show",
        "core show settings",
        "logger show",
    )
    if normalized.startswith(sensitive):
        raise Refused("sensitive_output")
    if any(
        word in normalized.split()
        for word in (
            "stop",
            "restart",
            "reload",
            "unload",
            "load",
            "originate",
            "set",
            "add",
            "remove",
            "send",
        )
    ):
        raise Refused("mutating_operation")
    for key, command in COMMANDS.items():
        if normalized == command.value:
            return key
    raise Refused("unreviewed_form")


QUEUE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")


def valid_queue(value):
    # The native `queue show rules` form is a different command, not an
    # unambiguous exact queue selector. Do not permit its reserved operand.
    return (
        type(value) is str
        and QUEUE_NAME.fullmatch(value) is not None
        and value.lower() != "rules"
    )


def resolve_request(text):
    if type(text) is str:
        from .catalog_applications import valid_application
        match=re.fullmatch(r"core show application ([A-Za-z][A-Za-z0-9_]{0,63})",text)
        if match and valid_application(match[1]):return "application",match[1]
        if text.startswith("core show application") and text!="core show applications":raise Refused("unreviewed_form")
    # Alias only: service routes to the existing registration reader, not this helper catalog.
    if text == "pjsip show registrations":
        return "registrations", None
    if type(text) is str:
        from .catalog_modules import valid_module

        match = re.fullmatch(
            r"(?i:module +show +like) +([A-Za-z][A-Za-z0-9_-]{0,59}\.so)", text
        )
        if match and valid_module(match[1]) and match[1] != "res_pjsip.so":
            return "module", match[1]
        if re.match(r"(?i:module +show +like)(?: |$)", text) and not (
            match and match[1] == "res_pjsip.so"
        ):
            raise Refused("unreviewed_form")
    if type(text) is str and len(text) <= 128:
        match = re.fullmatch(
            r"(?i:queue +show) +([A-Za-z0-9_][A-Za-z0-9_-]{0,63})", text
        )
        if match and valid_queue(match[1]):
            return "queue", match[1]
    from .installed_displays import CURATED_ALIASES, eligible, private_form
    if type(text) is str and len(text) <= 128 and private_form(text.lower()):
        raise Refused("sensitive_output")
    if type(text) is str and text in CURATED_ALIASES:
        return CURATED_ALIASES[text], None
    if eligible(text):
        return "installed_display", text
    return resolve(text), None


def _number(value):
    if len(value) > 10 or int(value) > 2**31 - 1:
        raise ctl.UnrecognisedOutput()
    return int(value)


def _duration(text):
    units = {
        "year": 31536000,
        "week": 604800,
        "day": 86400,
        "hour": 3600,
        "minute": 60,
        "second": 1,
    }
    parts = text.split(", ")
    result = 0
    previous = 31536001
    for part in parts:
        match = re.fullmatch(r"(\d{1,10}) (year|week|day|hour|minute|second)s?", part)
        if not match or units[match[2]] >= previous:
            raise ctl.UnrecognisedOutput()
        previous = units[match[2]]
        result += _number(match[1]) * previous
    if result > 2**53 - 1:
        raise ctl.UnrecognisedOutput()
    return result


def parse(key, text, *, queue=None, module=None, application=None, listing_schema=1):
    if key in {"applications","application"}:
        from . import catalog_applications
        if queue is not None or module is not None or listing_schema!=1 or (key=="application")!=(application is not None):raise ctl.UnrecognisedOutput()
        return catalog_applications.parse(text,application)
    if application is not None:raise ctl.UnrecognisedOutput()
    if module is not None and (key != "module" or listing_schema != 1):
        raise ctl.UnrecognisedOutput()
    if type(listing_schema) is not int or listing_schema not in {1, 2, 3}:
        raise ctl.UnrecognisedOutput()
    if listing_schema in {2, 3}:
        from . import catalog_pjsip

        if queue is not None:
            raise ctl.UnrecognisedOutput()
        return catalog_pjsip.parse(key, text, active=listing_schema == 3)
    if key in {"bridges", "bridge_technologies"}:
        from . import catalog_bridges

        if queue is not None or module is not None:
            raise ctl.UnrecognisedOutput()
        return catalog_bridges.parse(key, text)
    if key in {"taskprocessors", "taskprocessor_alerts"}:
        from . import catalog_workload

        if queue is not None:
            raise ctl.UnrecognisedOutput()
        return catalog_workload.parse(key, text)
    if key in {"modules", "module"}:
        from . import catalog_modules

        if queue is not None or (key == "module") != (module is not None):
            raise ctl.UnrecognisedOutput()
        return catalog_modules.parse(text, module)
    if type(text) is not str or len(text.encode()) > 65536 or "\x00" in text:
        raise ctl.UnrecognisedOutput()
    if key in {
        "codecs",
        "codecs_audio",
        "codecs_video",
        "codecs_image",
        "codecs_text",
        "channeltypes",
        "file_formats",
        "image_formats",
        "pjsip_version",
    }:
        from . import catalog_media

        if queue is not None:
            raise ctl.UnrecognisedOutput()
        return catalog_media.parse(key, text)
    if key == "queue":
        from . import catalog_queue

        return catalog_queue.parse(text, queue)
    if queue is not None:
        raise ctl.UnrecognisedOutput()
    if key in {
        "version",
        "uptime_seconds",
        "calls",
        "calls_uptime",
        "calls_uptime_seconds",
    }:
        from . import catalog_core

        return catalog_core.parse(key, text)
    if key in {"queues", "endpoints", "contacts"}:
        from . import catalog_inventory

        return catalog_inventory.parse(key, text)
    text = text.strip("\r\n")
    if key == "uptime":
        match = re.fullmatch(r"System uptime: ([^\n]+)\r?\nLast reload: ([^\n]+)", text)
        if match:
            return {
                "uptime_seconds": _duration(match[1]),
                "reload_seconds": _duration(match[2]),
            }
    elif key == "channels":
        match = re.fullmatch(
            r"(\d+) active channels?\r?\n(\d+) active calls?\r?\n(\d+) calls? processed",
            text,
        )
        if match:
            channels, calls, processed = map(_number, match.groups())
            if calls <= channels:
                return {
                    "active_channels": channels,
                    "active_calls": calls,
                    "calls_processed": processed,
                }
    elif key == "pjsip_module":
        header = r"Module\s+Description\s+Use Count\s+Status\s+Support Level\r?\n"
        match = re.fullmatch(
            header
            + r"res_pjsip\.so\s+Basic SIP resource\s+(\d+)\s+Running\s+core\r?\n1 modules loaded",
            text,
        )
        if match:
            return {"state": "running", "use_count": _number(match[1])}
        if re.fullmatch(header + r"0 modules loaded", text):
            return {"state": "not_loaded", "use_count": 0}
    raise ctl.UnrecognisedOutput()

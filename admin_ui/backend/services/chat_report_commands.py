"""Explicit report commands for the current linked account and conversation."""
import re
from services import chat_links, chat_subscriptions as subs

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAY = r"(?P<days>every day|daily|(?:every )?weekdays?|" + "|".join(_WEEKDAYS) + r")"
_TIME = r"(?P<hours>\d{1,2})(?::(?P<minutes>\d{2}))?\s*(?P<period>am|pm)?"
_REQUEST = r"send (?:me|us) (?:(?:the|a) )?(?:day['’]s summary|daily (?:summary|report))"
_SCHEDULE = (
    re.compile(rf"(?:{_REQUEST} at |/reports schedule ){_TIME}\s+(?:on )?{_DAY}"),
    re.compile(rf"(?:{_REQUEST} )?(?:every )?{_DAY} at {_TIME}"),
)
_MANAGE = re.compile(r"/reports (pause|resume|cancel|send) ([a-f0-9]{32})")
_AFTER_CALL = re.compile(r"/reports after-call (all|failed|transferred)(?: for ([a-z0-9_-]{1,64}))?")
_ALERTS = re.compile(r"/reports alerts(?: quiet (\d\d:\d\d)-(\d\d:\d\d))?")
_HELP = ("Use /reports to list subscriptions. To subscribe, try /reports schedule 18:00 weekdays, "
         "/reports after-call failed, or /reports alerts quiet 22:00-06:00. "
         "Use /reports pause, resume, send or cancel followed by the listed ID.")
_CONFIRM = " confirm cloud policy"


def handle(principal, text):
    command = " ".join(text.casefold().split()).rstrip(".")
    confirmed = command.endswith(_CONFIRM)
    if confirmed:
        command = command.removesuffix(_CONFIRM)
    schedule = next((match for pattern in _SCHEDULE if (match := pattern.fullmatch(command))), None)
    if not schedule and not (command == "/reports" or command.startswith("/reports ")):
        return None
    owner = principal.on_behalf_of.id
    try:
        if schedule:
            parts = schedule.groupdict()
            hours, minutes, period = parts["hours"], parts["minutes"], parts["period"]
            days = parts["days"].removeprefix("every ")
            hour = int(hours)
            if (period and not 1 <= hour <= 12) or (not period and hour>23) or int(minutes or 0)>59:
                return _HELP
            if period:
                hour = hour % 12 + (12 if period=="pm" else 0)
            clock = f"{hour:02}:{int(minutes or 0):02}"
            if days in _WEEKDAYS:
                weekdays, label = [_WEEKDAYS.index(days)], f"every {days.title()}"
            elif days in {"weekday", "weekdays"}:
                weekdays, label = list(range(5)), "weekdays"
            else:
                weekdays, label = list(range(7)), "every day"
            settings = {"weekdays": weekdays, "local_time": clock}
            confirmation = f"Report scheduled for {label} at {clock} ({subs._zone()}). Send /reports to manage it."
        elif match := _AFTER_CALL.fullmatch(command):
            settings = {"kind":"after_call","outcome":match[1],"agent":match[2]}
            confirmation = "After-call posts enabled for this conversation."
        elif match := _ALERTS.fullmatch(command):
            settings = {"kind":"alert","quiet_start":match[1],"quiet_end":match[2]}
            confirmation = "Alerts enabled for this conversation."
        else:
            rows = {item["handle"]:item for item in subs.mine(owner)
                    if item["link_id"]==principal.link_id and item["group_id"]==principal.group_id}
            if command == "/reports":
                if not rows:
                    return "No subscriptions in this conversation. "+_HELP
                return "\n".join(f"{handle} · {item['kind']} · {'paused' if item['paused'] else item['state']}"
                                 for handle,item in rows.items())
            action = _MANAGE.fullmatch(command)
            if not action:
                return _HELP
            op,handle = action.groups()
            if handle not in rows:
                return "That subscription belongs to another chat or has been removed. Send /reports to see this chat’s subscriptions."
            version = rows[handle]["version"]
            if op=="cancel":
                subs.cancel(owner,handle,version,actor=principal)
                return "Subscription cancelled."
            if op=="send":
                subs.send_now(owner,handle,actor=principal)
                return "Fresh delivery requested."
            subs.edit(owner,handle,subs.ReportChange(version=version,paused=op=="pause"),actor=principal)
            return "Subscription paused." if op=="pause" else "Subscription resumed."
        if principal.channel=="whatsapp" and not confirmed:
            link = next((item for item in chat_links.list_links(owner) if item["id"]==principal.link_id),None)
            if link and link["report"]["mode"]=="WHATSAPP-BUSINESS":
                return ("Outside the 24-hour customer window, AVA holds the report or sends a static template notice. "
                        "To save, repeat the command followed by 'confirm cloud policy'.")
        spec = subs.ReportInput(link_id=principal.link_id,group_id=principal.group_id,**settings)
        subs.subscribe(owner,spec,actor=principal)
        return confirmation
    except (ValueError, chat_links.Refused, chat_links.RateLimited, subs.Conflict):
        return "This report request is unavailable. Check your grants, link, destination and schedule in Reports."

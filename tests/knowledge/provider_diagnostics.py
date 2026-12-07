"""Harness-only HTTP diagnostics. Do not retain headers, keys, URLs or provider text."""
from contextlib import asynccontextmanager
import json
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from types import SimpleNamespace
import aiohttp


class ProviderFailure(Exception):
    def __init__(self, kind, *, status=None, body_class=None, stop=False):
        self.detail = {"class":kind,"status":status,"body_class":body_class}
        self.stop = stop
        self.transient = status == 429 or (isinstance(status,int) and 500 <= status <= 599)
        super().__init__(kind)


class RunStopped(ValueError):
    """A budget reservation or required provider health gate stopped the run."""


def classify(data):
    try:
        body = json.loads(data)
    except (ValueError,UnicodeError,RecursionError):
        return "invalid_json"
    if not isinstance(body,dict):
        return "unexpected_json"
    error = body.get("error")
    if isinstance(error,dict):
        for field in ("status","type","code"):
            value = error.get(field)
            if isinstance(value,str) and value in {
                "UNAVAILABLE","INTERNAL","RESOURCE_EXHAUSTED","PERMISSION_DENIED",
                "NOT_FOUND","INVALID_ARGUMENT","FAILED_PRECONDITION","rate_limit_exceeded",
                "invalid_request_error","server_error","insufficient_quota","model_not_found",
            }:
                return value
        return "provider_error_object"
    choices = body.get("choices") or body.get("candidates")
    if not isinstance(choices,list) or not choices or not isinstance(choices[0],dict):
        return "missing_candidate"
    first = choices[0]
    msg = first.get("message") or {}
    if not isinstance(msg,dict):
        return "invalid_message"
    if msg.get("refusal") or first.get("finishReason") in ("SAFETY","BLOCKLIST","PROHIBITED_CONTENT"):
        return "refusal"
    if first.get("finish_reason") in ("length","content_filter") or first.get("finishReason")=="MAX_TOKENS":
        return "output_limited"
    if first.get("finishReason")=="MALFORMED_FUNCTION_CALL":
        return "malformed_tool_call"
    if "tool_calls" in msg:
        try:
            for call in msg["tool_calls"]:
                fn = call["function"]
                args = json.loads(fn["arguments"])
                if fn["name"]!="search_knowledge" or not isinstance(args,dict) or set(args)!={"query"}:
                    return "malformed_tool_call"
        except (KeyError,TypeError,ValueError,RecursionError):
            return "malformed_tool_call"
        return "tool_call"
    if not msg.get("content") and not first.get("content"):
        return "empty_message"
    return "candidate"


_QUOTA_METRIC = re.compile(
    r"generativelanguage[.]googleapis[.]com/generate_content_"
    r"(?:(?:free|paid)_tier_)?(?:requests|(?:input_|output_|total_)?token(?:_count|s))"
)
_QUOTA_ID = re.compile(
    r"Generate(?:Content)?(?:Requests|(?:Input|Output|Total)?Tokens)"
    r"(?:Per(?:Minute|Day|Hour|Project|Model|User|Region)){1,7}(?:-(?:Free|Paid)Tier)?"
)


def quota_details(data, retry_after):
    """Store only recognized quota identifiers, numeric limits and relative retry delays."""
    fields = {}
    if isinstance(retry_after, str) and len(retry_after) < 80:
        if re.fullmatch(r"[0-9]{1,9}", retry_after):
            fields["retry_after_seconds"] = int(retry_after)
        else:
            try:
                date = parsedate_to_datetime(retry_after)
                seconds = (date - datetime.now(timezone.utc)).total_seconds()
                fields["retry_after_seconds"] = max(0, seconds)
            except (ValueError, TypeError, OverflowError):
                pass
    try:
        details = json.loads(data)["error"]["details"]
    except (KeyError, TypeError, ValueError, RecursionError):
        return fields
    if not isinstance(details, list):
        return fields
    for detail in details:
        if not isinstance(detail, dict):
            continue
        kind = detail.get("@type")
        if kind == "type.googleapis.com/google.rpc.RetryInfo":
            delay = detail.get("retryDelay")
            if isinstance(delay, str) and re.fullmatch(r"[0-9]{1,9}(?:[.][0-9]{1,9})?s", delay):
                fields["retry_info_seconds"] = float(delay[:-1])
        if kind != "type.googleapis.com/google.rpc.QuotaFailure":
            continue
        violations = detail.get("violations")
        if not isinstance(violations, list):
            continue
        for row in violations[:16]:
            if not isinstance(row, dict):
                continue
            quota = {}
            metric, limit_id = row.get("quotaMetric"), row.get("quotaId")
            if isinstance(metric, str) and _QUOTA_METRIC.fullmatch(metric):
                quota["metric"] = metric
            if isinstance(limit_id, str) and _QUOTA_ID.fullmatch(limit_id):
                quota["limit_id"] = limit_id
            if quota:
                limit = row.get("quotaValue")
                if isinstance(limit, (int, str)) and re.fullmatch(r"[0-9]{1,14}", str(limit)):
                    quota["limit"] = int(limit)
                fields.setdefault("quota", []).append(quota)
    return fields


class ObservedSession:
    def __init__(self, model, factory):
        self.model = model
        self.session = (factory or aiohttp.ClientSession)()

    @property
    def closed(self):
        return self.session.closed

    async def close(self):
        await self.session.close()

    @asynccontextmanager
    async def post(self, *args, **kwargs):
        self.model.requests += 1
        self.model.http = (None,None)
        async with self.session.post(*args, **kwargs) as response:
            data = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                if len(data)+len(chunk) > 128*1024:
                    raise ProviderFailure("oversized_response",status=response.status)
                data.extend(chunk)
            status = response.status
            shape = classify(data)
            self.model.http = (status,shape)
            if status != 200:
                stop = (self.model.provider == "google" and not self.model.received_success
                        and (status == 503 or (status == 404 and shape == "NOT_FOUND")))
                failure = ProviderFailure("http_error", status=status, body_class=shape, stop=stop)
                if self.model.provider == "google" and status == 429:
                    retry_after = getattr(response, "headers", {}).get("Retry-After")
                    failure.detail.update(quota_details(data, retry_after))
                raise failure
            self.model.received_success = True
            class Stream:
                async def iter_chunked(self, size):
                    for i in range(0,len(data),size):
                        yield data[i:i+size]
            yield SimpleNamespace(status=status,content=Stream())

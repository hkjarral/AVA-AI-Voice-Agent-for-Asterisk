from __future__ import annotations

import asyncio
import os
import time
from typing import Any, Dict, List, Optional

import structlog

from .errors import MCPError, MCPProtocolError, MCPServerExited
from .stdio_framing import encode_message, decode_frame

logger = structlog.get_logger(__name__)


class MCPStdioClient:
    """Minimal MCP stdio client (JSON-RPC 2.0 + Content-Length framing)."""

    def __init__(
        self,
        *,
        server_id: str,
        command: List[str],
        cwd: Optional[str],
        env: Dict[str, str],
        restart_enabled: bool = True,
        max_restarts: int = 5,
        backoff_ms: int = 1000,
        default_timeout_ms: int = 10000,
    ):
        self.server_id = server_id
        self.command = list(command or [])
        self.cwd = cwd
        self.env = dict(env or {})
        self.restart_enabled = bool(restart_enabled)
        self.max_restarts = int(max_restarts)
        self.backoff_ms = int(backoff_ms)
        self.default_timeout_ms = int(default_timeout_ms)

        self._proc: Optional[asyncio.subprocess.Process] = None
        self._rx_task: Optional[asyncio.Task] = None
        self._stderr_task: Optional[asyncio.Task] = None
        self._exit_task: Optional[asyncio.Task] = None
        self._pending: Dict[int, asyncio.Future] = {}
        self._next_id = 1
        self._write_lock = asyncio.Lock()
        self._restarts = 0
        self._closing = False

    async def start(self) -> None:
        await self._ensure_started()

    async def stop(self) -> None:
        self._closing = True
        await self._shutdown_process()

    async def initialize(self) -> None:
        await self._ensure_started()
        await self.request(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "Asterisk-AI-Voice-Agent", "version": "dev"},
            },
        )
        await self.notify("initialized", {})

    async def list_tools(self) -> List[Dict[str, Any]]:
        await self._ensure_started()
        result = await self.request("tools/list", {})
        tools = result.get("tools", [])
        return tools if isinstance(tools, list) else []

    async def call_tool(
        self,
        *,
        name: str,
        arguments: Dict[str, Any],
        timeout_ms: Optional[int] = None,
        meta: Optional[Dict[str, Any]] = None,
        check_access=None,
    ) -> Dict[str, Any]:
        timeout = self.default_timeout_ms if timeout_ms is None else int(timeout_ms)
        params: Dict[str, Any] = {"name": name, "arguments": arguments or {}}
        if meta:
            params["_meta"] = meta
        options = {"check_access": check_access} if check_access is not None else {}
        return await self.request("tools/call", params, timeout_ms=timeout, **options)

    async def notify(self, method: str, params: Dict[str, Any]) -> None:
        await self._ensure_started()
        payload = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        await self._send(payload)

    async def request(self, method: str, params: Dict[str, Any], timeout_ms: Optional[int] = None, *, check_access=None) -> Dict[str, Any]:
        loop = asyncio.get_running_loop()
        timeout = float(timeout_ms) / 1000.0 if timeout_ms is not None and int(timeout_ms) > 0 else None
        deadline = loop.time() + timeout if timeout is not None and check_access is not None else None
        # Startup is shared. Do not interrupt the handshake on one tool's deadline.
        await self._ensure_started()
        if not self._proc or self._proc.returncode is not None:
            raise MCPServerExited(f"MCP server '{self.server_id}' is not running")
        if deadline is not None and loop.time() >= deadline:
            raise TimeoutError

        request_id = self._next_id
        self._next_id += 1
        fut: asyncio.Future = loop.create_future()
        self._pending[request_id] = fut
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}
        try:
            if check_access is None:
                # Preserve the response-only budget for existing public tools.
                await self._send(payload)
                response = await asyncio.wait_for(fut, timeout=timeout)
            else:
                async with asyncio.timeout_at(deadline):
                    await self._send(payload, check_access=check_access, deadline=deadline)
                    response = await fut
        finally:
            self._pending.pop(request_id, None)

        if not isinstance(response, dict):
            raise MCPProtocolError(f"Invalid MCP response type: {type(response).__name__}")

        if "error" in response and response["error"]:
            raise MCPError(str(response["error"]))

        result = response.get("result")
        if not isinstance(result, dict):
            # Some servers may return non-dict results; wrap for consistency.
            return {"value": result}
        return result

    async def _ensure_started(self) -> None:
        if self._closing:
            raise MCPServerExited(f"MCP server '{self.server_id}' is shutting down")

        if self._proc and self._proc.returncode is None:
            return

        if self._proc and self._proc.returncode is not None:
            await self._shutdown_process()

        if self._restarts > 0 and not self.restart_enabled:
            raise MCPServerExited(f"MCP server '{self.server_id}' is down and restart is disabled")

        if self._restarts > 0:
            await asyncio.sleep(max(0.0, float(self.backoff_ms) / 1000.0))

        if self._restarts > self.max_restarts and self.restart_enabled:
            raise MCPServerExited(f"MCP server '{self.server_id}' exceeded restart limit ({self.max_restarts})")

        if not self.command:
            raise MCPError(f"MCP server '{self.server_id}' missing command")

        # Per-server credentials are supplied explicitly in the MCP configuration.
        # Preserve the operator’s explicit proxy and certificate trust settings.
        launch_keys = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TMP", "TEMP",
                       "SYSTEMROOT", "SystemRoot", "WINDIR", "PATHEXT", "USERPROFILE",
                       "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
                       "http_proxy", "https_proxy", "all_proxy", "no_proxy",
                       "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
                       "NODE_EXTRA_CA_CERTS")
        env = {key: os.environ[key] for key in launch_keys if key in os.environ}
        env.update(self.env)

        logger.info("Starting MCP stdio server", server=self.server_id)
        self._proc = await asyncio.create_subprocess_exec(
            *self.command,
            cwd=self.cwd,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self._restarts += 1

        self._rx_task = asyncio.create_task(self._rx_loop(), name=f"mcp-rx-{self.server_id}")
        self._stderr_task = asyncio.create_task(self._stderr_loop(), name=f"mcp-stderr-{self.server_id}")
        self._exit_task = asyncio.create_task(self._exit_watch(), name=f"mcp-exit-{self.server_id}")

        # MCP handshake
        await self.initialize()

    async def _shutdown_process(self) -> None:
        proc = self._proc
        self._proc = None

        for task in (self._rx_task, self._stderr_task, self._exit_task):
            if task and not task.done():
                task.cancel()
        self._rx_task = None
        self._stderr_task = None
        self._exit_task = None

        # Fail any pending requests
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(MCPServerExited(f"MCP server '{self.server_id}' stopped"))
        self._pending.clear()

        if not proc:
            return

        try:
            if proc.returncode is None:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    proc.kill()
        except Exception:
            logger.debug("Failed to terminate MCP server", server=self.server_id, exc_info=True)

    async def _send(self, payload: Dict[str, Any], *, check_access=None, deadline=None) -> None:
        proc = self._proc
        if not proc or proc.returncode is not None or not proc.stdin:
            raise MCPServerExited(f"MCP server '{self.server_id}' is not running")

        data = encode_message(payload)
        async with self._write_lock:
            if check_access is not None:
                await check_access()
            # A guard may finish late or suppress cancellation. Never write past budget.
            if deadline is not None and asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError
            proc.stdin.write(data)
            await proc.stdin.drain()

    async def _rx_loop(self) -> None:
        proc = self._proc
        if not proc or not proc.stdout:
            return

        buf = bytearray()
        while True:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                return
            buf.extend(chunk)
            while True:
                msg, consumed = decode_frame(buf)
                if msg is None:
                    break
                del buf[:consumed]
                await self._handle_message(msg)

    async def _stderr_loop(self) -> None:
        proc = self._proc
        if not proc or not proc.stderr:
            return

        last_log_ts = 0.0
        while True:
            line = await proc.stderr.readline()
            if not line:
                return
            now = time.time()
            if now - last_log_ts > 0.25:
                last_log_ts = now
                logger.info("MCP server stderr", server=self.server_id, line=line.decode("utf-8", errors="replace").rstrip())

    async def _exit_watch(self) -> None:
        proc = self._proc
        if not proc:
            return
        rc = await proc.wait()
        if self._closing:
            return
        logger.warning("MCP server exited", server=self.server_id, returncode=rc)
        # Pending requests will error on next ensure_started; also fail them now.
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(MCPServerExited(f"MCP server '{self.server_id}' exited ({rc})"))

    async def _handle_message(self, msg: Dict[str, Any]) -> None:
        # JSON-RPC response
        if "id" in msg:
            req_id = msg.get("id")
            if isinstance(req_id, int) and req_id in self._pending:
                fut = self._pending[req_id]
                if not fut.done():
                    fut.set_result(msg)
            return
        # Notifications are ignored for now

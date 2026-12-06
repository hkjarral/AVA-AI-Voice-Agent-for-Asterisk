"""Exercise the optional component through JSON without importing its implementation."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[4]
LIMIT = 65536


async def run_native_bot(setup, exchange=None, *, timeout=10):
    """Run the pinned offline fixture; bound all protocol reads and reap on every exit."""
    with tempfile.TemporaryFile() as errors:
        process = await asyncio.create_subprocess_exec(
            sys.executable, str(ROOT / 'ava_bot/tests/delivery_bridge.py'),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=errors,
            env={'PATH': os.defpath, 'PYTHONPATH': str(ROOT), 'PYTHONDONTWRITEBYTECODE': '1'},
            limit=LIMIT,
        )
        try:
            async with asyncio.timeout(timeout):
                process.stdin.write(json.dumps(setup).encode() + b'\n')
                await process.stdin.drain()
                while True:
                    line = await process.stdout.readline()
                    if not line:
                        errors.seek(0)
                        raise AssertionError('Native fixture exited before result: ' + errors.read(4096).decode(errors='replace'))
                    assert len(line) <= LIMIT, 'Native fixture protocol limit exceeded'
                    frame = json.loads(line)
                    if frame['kind'] == 'result':
                        process.stdin.close()
                        assert await process.wait() == 0, 'Native fixture failed after result'
                        return frame['value']
                    assert frame['kind'] == 'request' and frame['path'] == '/internal/chat/deliveries'
                    assert exchange is not None
                    response = await exchange(frame['body'])
                    encoded = json.dumps(response).encode() + b'\n'
                    assert len(encoded) <= LIMIT, 'Core fixture protocol limit exceeded'
                    process.stdin.write(encoded)
                    await process.stdin.drain()
        finally:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await process.wait()
            if process.stdin is not None:
                process.stdin.close()

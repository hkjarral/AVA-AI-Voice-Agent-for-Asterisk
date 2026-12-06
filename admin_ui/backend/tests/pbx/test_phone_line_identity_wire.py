"""Actual fixed helper dispatch over an isolated synthetic AF_UNIX peer."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import socket, tempfile, os
from pbx_helper import ctl, ops


def test_directory_dispatch_uses_only_fixed_read_and_discards_uri_auth(monkeypatch):
    from test_registrations import listing

    with tempfile.TemporaryDirectory(dir="/tmp", prefix="avaline-") as folder:
        path = str(Path(folder) / "ctl")
        monkeypatch.setattr(ctl, "SOCKET_PATH", path)
        with socket.socket(
            socket.AF_UNIX, socket.SOCK_STREAM
        ) as server, ThreadPoolExecutor(1) as pool:
            server.bind(path)
            os.chown(path, -1, os.getegid())
            server.listen(1)
            server.settimeout(3)

            def peer():
                with server.accept()[0] as client:
                    client.sendall(b"fixture/123/20.20.1\n")
                    wire = client.recv(512)
                    client.sendall(
                        listing().replace("synthetic/", "callcentric_out/").encode()
                    )
                    return wire

            task = pool.submit(peer)
            result = ops.dispatch({"op": "registrations", "identity_schema": 2})
            assert (
                task.result(timeout=3) == b"cli quit after pjsip show registrations\x00"
            )
    assert result["registrations"][0]["default_name"] == "Callcentric out"
    assert "provider.invalid" not in str(result) and "hidden-auth" not in str(result)

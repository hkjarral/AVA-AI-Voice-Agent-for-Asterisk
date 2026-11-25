"""A value-free view of sockets held by this engine. RTP is allocated per call."""
from ipaddress import ip_address


def _bound(result, key, endpoints):
    scopes, ports = set(), set()
    for endpoint in endpoints:
        if not isinstance(endpoint, (list, tuple)) or len(endpoint) < 2:
            continue
        host, port = endpoint[:2]
        if type(port) is not int or not 1 <= port <= 65535:
            continue
        try:
            addr = ip_address(host)
        except ValueError:
            continue
        scopes.add("all" if addr.is_unspecified else "loopback" if addr.is_loopback else "specific")
        ports.add(port)
    for scope in ("all", "specific", "loopback"):
        if scope in scopes:
            result["bind_" + key] = scope
            break
    if len(ports) == 1:
        result["ports"][key] = (ports.pop(), None)


def _address(sock):
    try:
        return sock.getsockname()
    except (AttributeError, OSError):
        return None


def engine_evidence(engine):
    transport = getattr(engine.config, "audio_transport", None)
    result = {"section": "connection", "ports": {}}
    if (getattr(engine, "_knowledge_mount", None) or {}).get("state") == "engine_rebuild_required":
        result["knowledge_rebuild_required"] = True
    ari_host = getattr(getattr(engine.config, "asterisk", None), "host", None)
    if isinstance(ari_host, str):
        try:
            result["pbx_loopback"] = ip_address(ari_host.strip("[]")).is_loopback
        except ValueError:
            if ari_host.lower() == "localhost":
                result["pbx_loopback"] = True
    ari = getattr(getattr(engine, "ari_client", None), "is_connected", None)
    if type(ari) is bool:
        result["asterisk_connected"] = ari
    _bound(result, "health", getattr(getattr(engine, "_health_runner", None), "addresses", ()))
    if transport not in ("audiosocket", "externalmedia", "websocket"):
        return result
    result["transport"] = transport
    if transport == "externalmedia":
        rtp = getattr(engine, "rtp_server", None)
        if rtp is None or not rtp.running:
            result["rtp_listening"] = False
        else:
            low, high = rtp.port_range
            samples = (_address(session.socket) for session in rtp.sessions.values())
            _bound(result, "rtp", (addr for addr in samples if addr and low <= addr[1] <= high))
            result["ports"]["rtp"] = (low, high)
            if "bind_rtp" in result:
                result["rtp_listening"] = True
    else:
        owner = getattr(engine, "audio_socket_server" if transport == "audiosocket" else "websocket_server", None)
        server = getattr(owner, "_server", None)
        if server is not None:
            _bound(result, transport, (_address(sock) for sock in server.sockets or ()))
        if transport == "audiosocket":
            result["audiosocket_listening"] = bool(server and server.is_serving() and "bind_audiosocket" in result)
    return result

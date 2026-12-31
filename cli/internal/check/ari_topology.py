"""Engine-side CLI probe. Mirror Admin's advisory ARI topology, never authorization."""
import ipaddress
import queue
import socket
import threading


def _check_pin(host, result):
    try:
        matched = False
        with open("/etc/hosts", encoding="utf-8", errors="replace") as entries:
            for line in entries:
                fields = line.partition("#")[0].lower().split()
                if host.removesuffix(".") in (name.removesuffix(".") for name in fields[1:]):
                    if not ipaddress.ip_address(fields[0]).is_loopback:
                        return
                    matched = True
        if matched:
            answers = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
            result.put(bool(answers) and all(ipaddress.ip_address(row[4][0]).is_loopback for row in answers))
    except (OSError, ValueError):
        pass


def local_ari(host):
    host = host.strip().lower()
    if host in ("", "localhost", "localhost.", "[::1]"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        pass
    # Bound resolver work without delaying shutdown of this one-shot probe.
    result = queue.SimpleQueue()
    worker = threading.Thread(target=_check_pin, args=(host, result), daemon=True)
    worker.start()
    worker.join(1)
    try:
        return result.get_nowait()
    except queue.Empty:
        return False

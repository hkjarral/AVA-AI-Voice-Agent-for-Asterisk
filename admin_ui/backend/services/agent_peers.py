"""Configured private bridge peers shared by admission and push routing."""
import ipaddress
import os


def private_address(value):
    try:
        address = ipaddress.ip_address(value)
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        if (address.version != 4 or not address.is_private or address.is_loopback
                or address.is_unspecified or address.is_link_local or address.is_multicast):
            return None
        return str(address)
    except (ValueError, TypeError):
        return None


def peers(legacy=None):
    values = (os.getenv("AVA_CHAT_BOT_PEER_IP", "").strip(),
              os.getenv("AVA_AGENT_PEER_IP", "").strip() if legacy is None else legacy)
    return list(dict.fromkeys(address for value in values if (address := private_address(value))))


def accepted_peer(actual, configured):
    try:
        address = private_address(actual[0])
    except (TypeError, IndexError):
        return None
    candidates = [configured] if isinstance(configured, str) else configured
    return address if address is not None and address in candidates else None

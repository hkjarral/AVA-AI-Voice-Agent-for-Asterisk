"""Naming contract shared by the PBX preview and engine's local diagnostic."""

import hashlib


def context_name(slug: str) -> str:
    name = "from-ai-agent-" + slug
    if len(name) <= 64:
        return name
    return name[:47] + "-" + hashlib.sha256(slug.encode()).hexdigest()[:16]

"""Frozen 7.7.4 text update path, from admin_ui/backend/agents_store.py at 329661ea.
The historical methods are copied verbatim. The fixture opens an existing upgraded DB only.
"""
import sqlite3
from datetime import datetime, timezone


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentsStore:
    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row

    COLUMNS = ["id","slug","display_name","extension","role_label","provider","voice",
               "greeting","prompt","tools_json","tool_configs_json","hangup_policy_json","mcp_json","audio_profile","extra_json",
               "is_operator_managed","is_active","is_default","source_file",
               "created_at","updated_at","notes",
               "email_recipient","email_from","email_enabled","avatar_preset","avatar_image"]

    def get_by_slug(self, slug):  # -> dict | None
        r = self.conn.execute("SELECT * FROM agents WHERE slug=?", (slug,)).fetchone()
        return dict(r) if r else None

    def update(self, slug, **fields) -> dict:
        allowed = set(self.COLUMNS) - {"id","slug","created_at","is_default"}
        sets, vals = [], []
        for k, v in fields.items():
            if k not in allowed: raise ValueError(f"field not updatable: {k}")
            sets.append(f"{k}=?"); vals.append(v)
        sets.append("updated_at=?"); vals.append(_now()); vals.append(slug)
        with self.conn:
            self.conn.execute(f"UPDATE agents SET {', '.join(sets)} WHERE slug=?", vals)
        self._ensure_default_invariant()
        return self.get_by_slug(slug)

    def _ensure_default_invariant(self):
        """Exactly-one-default among active agents (spec §8.1).
        Returns the promoted slug if a promotion happened (A4 surfaces it in UI), else None."""
        if self.get_default() is not None:
            return None
        r = self.conn.execute(
            "SELECT slug FROM agents WHERE is_active=1 ORDER BY created_at LIMIT 1").fetchone()
        if r is None:
            return None   # no active agents — UI shows empty state; engine uses fallback prompt
        with self.conn:
            self.conn.execute("UPDATE agents SET is_default=0 WHERE is_default=1")
            self.conn.execute("UPDATE agents SET is_default=1 WHERE slug=?", (r[0],))
        return r[0]

    def get_default(self):
        r = self.conn.execute(
            "SELECT * FROM agents WHERE is_default=1 AND is_active=1").fetchone()
        return dict(r) if r else None

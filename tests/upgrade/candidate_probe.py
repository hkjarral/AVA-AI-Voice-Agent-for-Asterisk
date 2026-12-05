"""Execute the candidate engine's production snapshot with fixture-only storage."""
import json
import os
from pathlib import Path
import sys

from src.config import load_config
from src.core.legacy_agent_migration import ensure_legacy_contexts_imported
from src.core.resolution_snapshot import AgentSource, snapshot

cfg = load_config("/app/project/config/ai-agent.yaml")
ensure_legacy_contexts_imported(
    cfg.dict().get("contexts") or {}, contexts_for_hash=getattr(cfg, "_legacy_contexts_for_hash", None))
selectors = tuple(n for group in json.load(sys.stdin).values() for n in group)
result = snapshot(cfg, AgentSource(Path(os.environ["AGENTS_DB_PATH"]), selectors))
print("E1_RESULT=" + json.dumps(result))

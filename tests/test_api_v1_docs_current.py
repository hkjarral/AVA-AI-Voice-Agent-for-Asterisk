"""Keep the original v1 compatibility baseline independent of subsequent docs generation."""
import hashlib
from pathlib import Path


def test_original_v1_compatibility_baseline_is_frozen():
    path = Path(__file__).resolve().parent / "snapshots" / "api_v1.json"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == (
        "570c09f14134af416a1f21be6c1d98f9d7089acf19abfa5de4e97170d6a477bb"
    )

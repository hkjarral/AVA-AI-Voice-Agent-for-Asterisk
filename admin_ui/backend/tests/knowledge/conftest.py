"""Give synthetic Admin vaults the same explicit data-mount admission as Compose."""
import pytest

from src.knowledge import mount


@pytest.fixture(autouse=True)
def temporary_mount(tmp_path, monkeypatch):
    table = tmp_path / "test-mountinfo"
    table.write_text(f"21 1 8:1 /fixture {tmp_path/'data'} rw,relatime - ext4 /fixture rw\n")
    monkeypatch.setattr(mount, "MOUNTINFO", table)

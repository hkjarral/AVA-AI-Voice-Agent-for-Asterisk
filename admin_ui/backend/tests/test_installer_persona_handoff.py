"""Exercise the real terminal persona prompts and the fresh wizard's HTTP handoff."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

from dotenv import dotenv_values
import pytest
import yaml

from test_onboarding_journey import install, setup
from agents_store import AgentsStore
from src.config import load_config
from src.core.agent_text_markers import owns_text
from src.core.resolution_snapshot import AgentSource, snapshot


@pytest.mark.parametrize("backend", ["python", "system"] + (["yq"] if shutil.which("yq") else []))
@pytest.mark.parametrize("greeting,role", [
    ("Welcome to the visitor desk.", "Visitor information specialist"),
    (r'Welcome to the "Visitor Desk" at A & B | C:\visits.', r"""A "docent" at Ann's A & B | C:\desk"""),
])
def test_terminal_persona_survives_fresh_install_and_wizard(install, monkeypatch, greeting, role, backend):
    client, site = install
    root = Path(__file__).resolve().parents[3]
    base = site / "config/ai-agent.yaml"
    shutil.copyfile(root / "config/ai-agent.yaml", base)
    original_yaml = yaml.safe_load(base.read_text())
    script = (root / "install.sh").read_text().rsplit('\nmain "$@"', 1)[0]
    # The operator's interactive reads, dotenv persistence and YAML write execute
    # unchanged. The socket/ARI checks are the only unavailable external services.
    # Exercise both the Python YAML loader and the host-tools-only fallback on
    # machines with different installed tools. Keep all other commands real.
    ignored = {"system": "yq|python3", "python": "yq", "yq": "unavailable_fixture_command"}[backend]
    script += "\ncommand() { if [[ $1 == -v ]]; then case $2 in " + ignored + ") return 1;; esac; fi; builtin command \"$@\"; }\n"
    script += "\nensure_docker_sock_env() { :; }\nvalidate_ari_connection() { :; }\nconfigure_env\nupdate_yaml_llm\n"
    with (site / ".env").open("a") as stream:
        stream.write('GREETING="Prev"\nAI_ROLE="Prev"\n')
    path = str(Path(sys.executable).parent) + ":/usr/bin:/bin"
    if backend == "yq":
        path = str(Path(shutil.which("yq")).parent) + os.pathsep + path
    process_env = {"PATH": path, "HOME": str(site)}
    proc = subprocess.run(["bash", "-c", script], cwd=site, env=process_env,
                          input="\n" * 5 + greeting + "\n" + role + "\n", capture_output=True, text=True,
                          timeout=20)
    assert proc.returncode == 0
    # Keeping the displayed defaults on a second run must not double-escape
    # YAML/dotenv quote or backslash sequences from the first save.
    kept = subprocess.run(["bash", "-c", script], cwd=site, env=process_env,
                          input="\n" * 7, capture_output=True, text=True, timeout=20)
    assert kept.returncode == 0
    env = dotenv_values(site / ".env")
    assert (env["GREETING"], env["AI_ROLE"]) == (greeting, role)
    loaded = client.get("/wizard/load-config").json()
    assert (loaded["greeting"], loaded["ai_role"]) == (greeting, role)
    # A fresh install has no Agent and uses the shipped default route.
    monkeypatch.setenv("ASTERISK_ARI_USERNAME", "fixture")
    monkeypatch.setenv("ASTERISK_ARI_PASSWORD", "fixture")
    cfg = load_config(str(base))
    default = snapshot(cfg, AgentSource(site / "data/operator/agents.db"))[0]
    assert default["agent"] is None
    assert client.post("/wizard/save", json=setup(greeting=loaded["greeting"], ai_role=loaded["ai_role"])).status_code == 200
    with AgentsStore() as store:
        row = store.get_default()
    assert row["greeting"] == greeting and role in row["prompt"]
    assert owns_text(row, "prompt") and owns_text(row, "greeting")
    text = yaml.safe_load(base.read_text())["llm"]
    assert (text["initial_greeting"], text["prompt"]) == (greeting, role)
    assert default["greeting"] == greeting
    updated_yaml = yaml.safe_load(base.read_text())
    original_yaml["llm"].update(initial_greeting=greeting, prompt=role)
    original_yaml["llm"].setdefault("model", "gpt-4o")
    assert updated_yaml == original_yaml

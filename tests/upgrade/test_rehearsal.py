import importlib.util
import sys
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("upgrade_rehearsal", Path(__file__).with_name("rehearse.py"))
rehearse = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rehearse)


def test_only_explicit_isolated_linux_daemon(monkeypatch):
    from uuid import UUID
    daemon_id = str(UUID(int=17))
    for endpoint in ("", "tcp://localhost:2375", "ssh://host", "unix://relative"):
        with pytest.raises(ValueError):
            rehearse.Daemon(endpoint, daemon_id)
    with pytest.raises(ValueError):
        rehearse.Daemon("unix:///var/run/docker.sock", "")
    daemon = rehearse.Daemon("unix:///var/run/docker.sock", daemon_id)

    def status(actual, containers=b"", volumes=b""):
        results = [actual, containers, b"", volumes, b""]
        monkeypatch.setattr(daemon, "docker", lambda *args: results.pop(0))
    status((daemon_id + " linux").encode())
    daemon.check()
    for actual, containers, volumes in ((b"different linux",b"",b""),
                                        ((daemon_id+" linux").encode(),b"operator",b""),
                                        ((daemon_id+" linux").encode(),b"",b"operator-data")):
        status(actual, containers, volumes)
        with pytest.raises(ValueError):
            daemon.check()


def test_api_rows_preserve_inheritance_and_disabled_agent():
    rows = rehearse.fixture_rows("inheriting_agents")
    assert [(r["greeting"], r["prompt"]) for r in rows] == [(None, ""), ("", "")]
    assert not next(r for r in rehearse.fixture_rows("collisions") if r["slug"] == "off_duty")["is_active"]
    assert rehearse.fixture_rows("yaml_only") == []


def test_projection_requires_each_field_and_rejects_duplicate_or_missing_route():
    row = dict.fromkeys(rehearse.FIELDS, None)
    row.update(selector="default", outcome="fallback_default")
    assert rehearse.compare([row], [dict(row, prompt_source="agent")]) is None
    for other in ([], [row, row], [dict(row, greeting="changed")]):
        with pytest.raises(ValueError):
            rehearse.compare([row], other)
    alternate = dict(row, selector="AI_AGENT", selector_value="desk")
    with pytest.raises(ValueError):
        rehearse.compare([row,alternate], [alternate,row])
    with pytest.raises(KeyError):
        rehearse.compare([row], [{}])


def test_migration_is_grouped_once_for_exactly_the_materialized_agents():
    states = {"desk":{"greeting":"materialized", "prompt":"inheriting"},
              "guide":{"greeting":"explicit", "prompt":"materialized"}}
    changes = [{"rev":5,"target":"agent:desk","group_id":"one","state":"committed"},
               {"rev":6,"target":"agent:guide","group_id":"one","state":"committed"}]
    rehearse.assert_group(states, changes)
    for bad in ([], changes[:1], [changes[0],dict(changes[1], group_id="two")],
                [*changes, changes[0]], [dict(changes[0],state="pending"),changes[1]]):
        with pytest.raises(ValueError):
            rehearse.assert_group(states,bad)
    rehearse.assert_group({"fixed":{"greeting":"explicit","prompt":"explicit"}}, [])


@pytest.mark.integration
def test_published_images_round_trip(tmp_path):
    import os
    required = ("AVA_E1_SOCKET", "AVA_E1_ENGINE", "AVA_E1_ADMIN", "AVA_E1_DAEMON_ID")
    if any(not os.environ.get(key) for key in required):
        pytest.skip("Set AVA_E1_SOCKET and candidate image IDs to run on the isolated daemon")
    import subprocess
    from uuid import uuid4
    prefix = "ava-e1-" + uuid4().hex[:12]
    for phase in ("before", "upgrade", "old-writer", "rollback", "forward"):
        subprocess.run([sys.executable, str(Path(__file__).with_name("rehearse.py")), phase,
                        "--socket", os.environ[required[0]], "--daemon-id", os.environ["AVA_E1_DAEMON_ID"], "--prefix", prefix, "--evidence", str(tmp_path),
                        "--engine",os.environ[required[1]],"--admin",os.environ[required[2]]],check=True)


def test_old_writer_clear_releases_one_field_and_preserves_other_agent():
    wanted = {"visitor_desk": {"present":False,"empty":True,"matches":False},
              "event_desk": {"present":True,"empty":False,"matches":True}}
    seen = [dict(rev=8, target="agent:visitor_desk", state="committed")]
    rehearse.assert_old_edit(wanted, seen)
    for markers, rows in ((dict(wanted, visitor_desk=dict(present=True,empty=False,matches=True)), seen),
                           (wanted, []), (wanted, seen + seen),
                           (wanted, [dict(seen[0], target="agent:event_desk")])):
        with pytest.raises(ValueError):
            rehearse.assert_old_edit(markers, rows)


def test_created_blank_agent_rehearsal_requires_actual_resolved_selector_and_unchanged_ownership():
    states = {"created_blank":{"greeting":"inheriting","prompt":"inheriting"}}
    row = {"selector":"AI_AGENT","selector_value":"created_blank","agent":"created_blank",
           "outcome":"resolved","provider":"desk_voice","pipeline":None,
           "greeting":"Welcome to the visitor desk.","prompt_sha256":"fixture-digest"}
    assert rehearse.blank_agent_route(states,[row]) == row
    for broken_states, rows in [
        ({"created_blank":{"greeting":"materialized","prompt":"inheriting"}},[row]),
        (states,[]),(states,[dict(row,agent="visitor_desk")]),(states,[dict(row,greeting=None)]),
        (states,[dict(row,selector="default")])]:
        with pytest.raises(ValueError):
            rehearse.blank_agent_route(broken_states,rows)

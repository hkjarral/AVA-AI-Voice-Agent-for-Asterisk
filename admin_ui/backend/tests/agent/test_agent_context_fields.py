"""Optional /context fields: the current time in the report zone."""
from datetime import datetime, timedelta, timezone

from services import business_profile

from .test_agent_gateway import agent, env  # noqa: F401 - the signed gateway fixture


def test_context_states_now_in_the_business_zone(agent, monkeypatch):
    post, turn, _, _ = agent
    monkeypatch.setattr(business_profile, "for_assistant",
                        lambda: business_profile.Profile(time_zone="America/New_York"))
    data = post("context", env(turn)).json()
    now = datetime.fromisoformat(data["now"])
    assert data["time_zone"] == "America/New_York" and now.utcoffset() in (timedelta(hours=-5), timedelta(hours=-4))
    assert abs(now - datetime.now(timezone.utc)) < timedelta(seconds=30)

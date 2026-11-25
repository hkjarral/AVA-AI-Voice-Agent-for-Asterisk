"""Additive native-button presentation negotiation; never authorization."""

from typing import Annotated, Literal
from pydantic import AfterValidator, Field

FEATURE = "operator_alert_buttons_v1"
FEATURE_V2 = "operator_alert_buttons_v2"
ActionV1 = Literal["alert_switch", "alert_restart", "wait_details", "call_alert_details"]
Action = Literal["alert_switch", "alert_restart", "wait_details", "call_alert_details", "pbx_alert_details"]


def unique(values):
    if len(values) != len(set(values)):
        raise ValueError("Repeated presentation capability")
    return values


Supported = Annotated[list[Action], Field(max_length=5), AfterValidator(unique)]


def supports(card, actions):
    return (
        bool(actions)
        and bool(card.get("buttons"))
        and all(button.get("action") in actions for button in card["buttons"])
    )

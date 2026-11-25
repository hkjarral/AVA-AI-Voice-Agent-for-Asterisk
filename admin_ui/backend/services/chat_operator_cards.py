"""Additive native-button presentation negotiation; never authorization."""

from typing import Annotated, Literal
from pydantic import AfterValidator, Field

FEATURE = "operator_alert_buttons_v1"
Action = Literal["alert_switch", "alert_restart", "wait_details", "call_alert_details"]


def unique(values):
    if len(values) != len(set(values)):
        raise ValueError("Repeated presentation capability")
    return values


Supported = Annotated[list[Action], Field(max_length=4), AfterValidator(unique)]


def supports(card, actions):
    return (
        bool(actions)
        and bool(card.get("buttons"))
        and all(button.get("action") in actions for button in card["buttons"])
    )

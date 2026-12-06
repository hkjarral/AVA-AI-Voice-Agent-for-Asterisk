"""Sanitized FreePBX 17 outbound route output; never contacts a host."""
import pytest

from pbx_helper import ctl, ops, routes
from services import pbx_launcher

NUMBER = "15555550123"


def route_output(*trunk_ids, name="primary"):
    dialout = "".join(
        f"                    {11 + index}. Gosub(macro-dialout-trunk,s,1({trunk},1${{EXTEN:1}},,off)) [extensions_additional.conf:{4981 + index}]\n"
        for index, trunk in enumerate(trunk_ids))
    return (
        "[ Included context 'outrt-1' created by 'pbx_config' ]\n"
        "  '_1NXXNXXXXXX' => 1. Gosub(macro-user-callerid,s,1(LIMIT,EXTERNAL)) [extensions_additional.conf:4971]\n"
        f"                    5. Set(_ROUTENAME={name})                [extensions_additional.conf:4975]\n"
        + dialout +
        "                    20. Gosub(macro-outisbusy,s,1())              [extensions_additional.conf:4990]\n"
        "\n" + BAD_NUMBER + "-= 2 extensions (20 priorities) in 2 contexts. =-\n"
    )


BAD_NUMBER = (
    "[ Included context 'bad-number' created by 'pbx_config' ]\n"
    "  '_X.' =>          1. ResetCDR()                                  [extensions_additional.conf:120]\n"
)
ONLY_BAD_NUMBER = BAD_NUMBER + "-= 1 extension (1 priority) in 1 context. =-\n"
GLOBALS = (
    "   OUT_3=SIP/provider_b\n   OUTDISABLE_3=on\n   OUT_5=SIP/provider_a\n   OUTDISABLE_5=off\n"
    "   OUT_7=PJSIP\n   SECRET_PASSWORD=not-for-output\n\n    -- 7 variable(s)\n"
)


def reader(extension, globals_text=GLOBALS):
    calls = []

    def rx(command, arg=None):
        calls.append((command, arg))
        return extension if command is ctl.Command.EXTENSION_SHOW else globals_text
    return rx, calls


def test_route_with_first_trunk_disabled_keeps_order_and_only_selected_globals():
    rx, calls = reader(route_output("3", "5"))
    result = routes.match(rx, NUMBER)
    assert result == {"matched": True, "custom": False, "context": "outrt-1", "name": "primary", "trunks": [
        {"id": "3", "name": "SIP/provider_b", "disabled": True},
        {"id": "5", "name": "SIP/provider_a", "disabled": False}]}
    assert calls == [(ctl.Command.EXTENSION_SHOW, NUMBER), (ctl.Command.DIALPLAN_SHOW, "globals")]
    assert "not-for-output" not in repr(result)


def test_pjsip_without_name_and_missing_globals_are_labelled_by_id():
    rx, _ = reader(route_output("7", "9"))
    assert routes.match(rx, NUMBER)["trunks"] == [
        {"id": "7", "name": "trunk 7 (PJSIP)", "disabled": False},
        {"id": "9", "name": "trunk 9", "disabled": False}]


@pytest.mark.parametrize("text", [ONLY_BAD_NUMBER, f"There is no existence of {NUMBER}@from-internal extension\n"])
def test_no_outbound_route_reads_no_globals(text):
    rx, calls = reader(text)
    assert routes.match(rx, NUMBER) == {"matched": False, "custom": False, "context": None, "name": None, "trunks": []}
    assert calls == [(ctl.Command.EXTENSION_SHOW, NUMBER)]


@pytest.mark.parametrize("text", ["", "No such command", route_output("5").replace("-= 2 extensions", "-= two extensions"),
                                  route_output("5").replace("macro-dialout-trunk", "macro-other")])
def test_unrecognised_output_is_refused(text):
    rx, _ = reader(text)
    with pytest.raises(ctl.UnrecognisedOutput):
        routes.match(rx, NUMBER)


def test_helper_op_is_a_fixed_socket_read_with_validated_number(monkeypatch):
    calls = []

    def run(command, arg=None, *, timeout_s, require_socket_identity=False):
        calls.append((command, arg, timeout_s, require_socket_identity))
        return route_output("5") if command is ctl.Command.EXTENSION_SHOW else GLOBALS

    monkeypatch.setattr(ctl, "run", run)
    assert ops.dispatch({"op": "route_match", "number": NUMBER})["trunks"][0]["name"] == "SIP/provider_a"
    assert calls == [(ctl.Command.EXTENSION_SHOW, NUMBER, 3, True), (ctl.Command.DIALPLAN_SHOW, "globals", 3, True)]
    for req in ({"op": "route_match", "number": "1@x"}, {"op": "route_match"},
                {"op": "route_match", "number": NUMBER, "command": "core stop now"}):
        with pytest.raises(ops.OperationError):
            ops.dispatch(req)
    assert len(calls) == 2
    assert "route_match" in pbx_launcher.SOCKET_ONLY and "route_match" in pbx_launcher.READ_OPS
    assert "route_match" not in pbx_launcher.WRITE_OPS


def test_globals_command_is_the_existing_bounded_dialplan_show():
    # No new CLI entry: "globals" is an ordinary argument of the existing read.
    assert ctl.Command.DIALPLAN_SHOW.value == "dialplan show"
    assert len(ctl.Command) == len({command.value for command in ctl.Command})
    with pytest.raises(ValueError):
        ctl.run(ctl.Command.DIALPLAN_SHOW, "globals extra")


def test_custom_rule_before_the_outbound_routes_is_reported_not_parsed():
    custom = ("[ Included context 'from-internal-custom' created by 'pbx_config' ]\n"
              "  '_1NXXNXXXXXX' => 1. NoOp(custom)                       [extensions_custom.conf:3]\n")
    rx, calls = reader(custom + route_output("5").replace("-= 2 extensions (20 priorities) in 2 contexts",
                                                          "-= 3 extensions (21 priorities) in 3 contexts"))
    assert routes.match(rx, NUMBER) == {"matched": False, "custom": True, "context": None, "name": None, "trunks": []}
    assert calls == [(ctl.Command.EXTENSION_SHOW, NUMBER)]


def test_bad_number_listed_first_does_not_hide_the_route():
    text = BAD_NUMBER + "\n" + route_output("5").split("\n\n", 1)[0] + "\n-= 2 extensions (20 priorities) in 2 contexts. =-\n"
    rx, _ = reader(text)
    assert routes.match(rx, NUMBER)["context"] == "outrt-1"

"""Record an optional service's outcome from the updater's final refresh step.

    python3 -m services.optional_install_record bot|agent EXIT_CODE   (installer output on stdin)

Run inside admin_ui by scripts/optional-refresh.sh. A failure is kept like an install
failure (bot: bot_setup_state, agent: agent_install) so the AVA Bot page shows it with
Retry; success clears it. Output is sanitised as for any install failure.
"""
import json
import sys

from services import bot_control, chat_links


def record(service, code, output):
    lines = (output or "").splitlines()
    if code == 0:
        disabled = ("AVA Bot disabled." if service == "bot" else "AVA agent disabled.") in lines
        if service == "bot":
            chat_links.set_setup_state(install_error="disabled" if disabled else None, install_failure=None)
        else:
            bot_control._set_agent_failure({"at": bot_control._iso(bot_control._now()), "disabled": True} if disabled else None)
        return
    failure = {"at": bot_control._iso(bot_control._now()), "code": code, "detail": bot_control.sanitize_output(output),
               "phase": "update"}
    if service == "bot":
        chat_links.set_setup_state(install_error="failed", install_failure=json.dumps(failure))
    else:
        bot_control._set_agent_failure(failure)


def main(argv, stdin=sys.stdin):
    if len(argv) != 2 or argv[0] not in ("bot", "agent") or not argv[1].isdigit():
        print("usage: python3 -m services.optional_install_record bot|agent EXIT_CODE", file=sys.stderr)
        return 2
    record(argv[0], int(argv[1]), stdin.read(64 * 1024))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

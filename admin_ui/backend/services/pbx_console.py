"""Privileged host CLI entry point invoked directly inside the Admin container."""
import argparse
import asyncio
import sys

from services import pbx_setup
from services.pbx_host_identity import HOST_CLI


def _confirm(prompt, source, output):
    print(prompt + " Type yes to continue: ", end="", file=output, flush=True)
    return source.readline().strip().lower() == "yes"


def _show_recovery(recovery, output):
    print(recovery["instructions"], file=output)
    if recovery.get("preimage_directory"):
        print(f"Private recovery directory: {recovery['preimage_directory']}", file=output)
    for command in recovery.get("commands", []):
        print(command, file=output)
    for item in recovery["files"]:
        print(f"{item['target']} ({item['state']}): {item['preimage']}", file=output)
        for command in item["commands"]:
            print(command, file=output)


def _show_result(result, output):
    for step in result.steps:
        print(f"{step['name']}: {step['outcome']} — {step['detail']}", file=output)
    print(f"{result.outcome}: {result.message}", file=output)
    if result.recovery:
        _show_recovery(result.recovery, output)
    return 0 if result.outcome in ("applied","already_up_to_date") else 1


async def execute(action, *, yes, source, output, test_extension=None, agent=None, remove_extension=False):
    from api.pbx import status_snapshot, _ownership_snapshot
    if action == "status":
        status = await status_snapshot(include_recovery=True)
        if status.journal_damaged:
            print("Setup journal damaged.", file=output)
            if status.manual_recovery:
                _show_recovery(status.manual_recovery.model_dump(), output)
            return 1
        if status.open_run:
            row = status.open_run
            print(f"Setup {row.state} at {row.step}.", file=output)
            if row.operation_active is True:
                print("Another setup operation is busy.", file=output)
            elif row.state in ("running", "rolling_back") and row.operation_active is None:
                print("The operation lock could not be verified. Check status again.", file=output)
            else:
                print("Open Asterisk setup and choose Finish cleaning up.", file=output)
            if row.recovery:
                _show_recovery(row.recovery.model_dump(), output)
            return 1
        print(f"{status.detection.mode}: {status.detection.guidance}", file=output)
        print(f"ARI connection: {status.detection.connection_status}", file=output)
        for target in status.detection.targets:
            print(f"{target.path}: managed block {target.block_state}", file=output)
        for item in status.guided_files:
            print(f"{item.path}\n{item.instruction}\n{item.text}", file=output)
        if status.guided_credentials:
            print(status.guided_credentials, file=output)
        return 1 if status.detection.mode == "unavailable" else 0
    if action == "undo":
        targets, proof = await asyncio.to_thread(_ownership_snapshot)
        if not targets:
            print("No AVA-owned changes to undo.", file=output)
            return 0
        for target in targets:
            print(f"{target.target}: {target.path}", file=output)
        if not yes and not _confirm("Remove the recorded AVA changes above?", source, output):
            return 1
        result = await pbx_setup.undo(HOST_CLI, expected_ownership=proof)
    elif action == "setup":
        options = {}
        if test_extension is not None or agent is not None:
            if not test_extension or not agent or remove_extension:
                raise ValueError("Supply both an extension and an agent.")
            options["test_extension"] = {"number": test_extension, "agent": agent}
        elif remove_extension:
            options["test_extension"] = None
        preview = await pbx_setup.preview(HOST_CLI, **options)
        for target in preview.plan.targets:
            print(f"{target.path}\n{target.masked_diff}", file=output)
            for warning in target.warnings:
                print(warning, file=output)
        replace = preview.plan.status == "needs_decision"
        if replace and (yes or not _confirm("Replace changes made inside an AVA block?", source, output)):
            print("Setup stopped. Review the operator's changes before replacing them.", file=output)
            return 1
        if not yes and not _confirm("Apply this Asterisk setup?", source, output):
            return 1
        result = await pbx_setup.apply(preview.plan_id, HOST_CLI, consent=True, replace_edit=replace)
    else:
        raise ValueError("Invalid console action.")
    return _show_result(result, output)


def main():
    parser = argparse.ArgumentParser(description="Manage Asterisk setup from the privileged local console.")
    parser.add_argument("action", choices=("status","setup","undo"))
    parser.add_argument("--yes", action="store_true")
    parser.add_argument("--test-extension")
    parser.add_argument("--agent")
    parser.add_argument("--remove-test-extension", action="store_true")
    args = parser.parse_args()
    if args.action != "setup" and (args.test_extension or args.agent or args.remove_test_extension):
        parser.error("Extension settings apply only to setup.")
    try:
        return asyncio.run(execute(args.action, yes=args.yes, source=sys.stdin, output=sys.stdout,
                                   test_extension=args.test_extension, agent=args.agent, remove_extension=args.remove_test_extension))
    except (KeyboardInterrupt, EOFError):
        return 1
    except Exception:
        print("Asterisk setup is unavailable. Run aava asterisk status and review the Asterisk page.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

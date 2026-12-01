"""Command line runner: `python -m tests.agent_evals.run [--k 5] [--tags regression] [--out report.json]`.

Offline by default (scripted model, fake judge). `--live` needs AVA_EVAL_LIVE=1 and calls the
engine completion path; AVA_EVAL_TOKEN_BUDGET caps the run's tokens per trial model. `--check`
validates a live run's environment without calling the model (scripts/agent-evals-live.sh --dry-run).
"""

import argparse
import asyncio
import os
import sys
import time

from . import report, scenario
from .runner import run_scenario


def check(args):
    """Validate a live run's environment without calling the model; exit 0 when it can run."""
    from .replay_core import TOOLS

    problems, facts = [], {}
    selected = scenario.load_all(args.scenarios, tags=args.tags, ids=args.ids)
    facts["scenarios"] = len(selected)
    try:
        from src.core.assistant_model import _MODEL_TOOLS
        missing = sorted(set(TOOLS) - _MODEL_TOOLS)
        if missing:
            problems.append(f"the engine does not accept these tools: {', '.join(missing)}")
    except ImportError:
        problems.append("the engine's tool list could not be read (src/ is not on the path)")
    try:
        from assistant.settings import settings  # Admin backend: present only inside the admin_ui container.
        current = settings()
        facts["provider"] = current.get("provider")
        if not current.get("enabled"):
            problems.append("Ask AVA's model is not switched on in Admin, so the engine has no provider to call")
    except ImportError:
        problems.append("the Admin backend could not be imported (run inside the admin_ui container)")
    for problem in problems:
        print(f"  not ready: {problem}")
    print(f"check {'ok' if not problems else 'failed'}: " + ", ".join(f"{k} {v}" for k, v in facts.items()))
    return 0 if not problems else 1


async def main_async(args):
    started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    selected = scenario.load_all(args.scenarios, tags=args.tags, ids=args.ids)
    results = []
    for item in selected:
        results.append(await run_scenario(item, k=args.k, live=args.live))
    built = report.build(results, mode="live" if args.live else "offline", model="engine" if args.live else "scripted",
                         k=args.k or "per-scenario", threshold=args.threshold, started=started)
    report.write(built, args.out)
    s = built["summary"]
    print(f"{s['scenarios']} scenarios, {s['trials']} trials: pass@1 {s['pass_at_1']}, mean {s['mean_score']}, "
          f"pass^k {s['mean_pass_hat_k']}, safety violations {s['safety_violations']}; gate {'ok' if built['gate']['ok'] else 'BLOCKED'}")
    for failing in built["gate"]["failing"]:
        print(f"  blocked: {failing['id']} ({failing['reason']})")
    print(f"report: {args.out}")
    return 0 if built["gate"]["ok"] else 1


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenarios", default=str(scenario.SCENARIOS))
    parser.add_argument("--k", type=int, default=None, help="trials per scenario (default: the scenario's own)")
    parser.add_argument("--tags", nargs="*")
    parser.add_argument("--ids", nargs="*")
    parser.add_argument("--live", action="store_true", default=os.getenv("AVA_EVAL_LIVE") == "1")
    parser.add_argument("--threshold", type=float, default=1.0)
    parser.add_argument("--out", default="tests/agent_evals/logs/report.json")
    parser.add_argument("--check", action="store_true", help="validate a live run's environment; no model call")
    args = parser.parse_args(argv)
    if args.check:
        return check(args)
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env bash
# Run the AVA agent evaluations against the real model, from inside the running admin_ui container.
#
# The kernel runs against each scenario's recorded Core answers; only the model calls are live. They go
# through the engine's completion path, signed by the Admin container's engine request signer, so this
# script never reads or writes a key: the engine already holds the provider's.
#
#   scripts/agent-evals-live.sh --dry-run          check the stack and the container, call no model
#   scripts/agent-evals-live.sh                    every scenario once (k=1)
#   scripts/agent-evals-live.sh --k 3 --ids more short-status
#
# Cost: one model call per round; most scenarios take two to six rounds. The eval requirements live in a
# venv under data/agent-evals/venv (ignored by git) and the report in data/agent-evals/live-<utc>.json.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
if [[ -n "${AAVA_COMPOSE_BIN:-}" ]]; then compose=("$AAVA_COMPOSE_BIN"); else compose=(docker compose); fi

service=admin_ui
project=/app/project
venv=data/agent-evals/venv
dry=0
k=1
passthrough=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --dry-run) dry=1; shift ;;
        --k) [[ $# -ge 2 && "$2" =~ ^[1-9][0-9]?$ ]] || { echo "--k needs a number from 1 to 99." >&2; exit 2; }
             k="$2"; shift 2 ;;
        --ids|--tags) flag="$1"; shift
             passthrough+=("$flag")
             while [[ $# -gt 0 && "$1" != --* ]]; do
                 [[ "$1" =~ ^[A-Za-z0-9_-]+$ ]] || { echo "Scenario ids and tags are letters, digits, - and _." >&2; exit 2; }
                 passthrough+=("$1"); shift
             done ;;
        -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
        *) echo "Unknown option: $1 (use --dry-run, --k, --ids or --tags)." >&2; exit 2 ;;
    esac
done

fail() { echo "$1" >&2; exit 1; }
# Enter as the Admin app user: a root shell cannot read the engine pairing material, so a
# live run as root fails every completion with "engine unavailable".
in_admin() { "${compose[@]}" exec -T --user 1000:1000 -w "$project" "$service" "$@"; }

running=$("${compose[@]}" ps --status running --services 2>/dev/null) || fail "Docker Compose could not list the stack's services."
grep -qx "$service" <<<"$running" || fail "The admin_ui container is not running. Start the stack first."
in_admin test -f tests/agent_evals/run.py || fail "The project is not mounted at $project inside admin_ui."
in_admin python3 -c 'import venv, ensurepip' || fail "Python in admin_ui cannot create a virtual environment."

stamp=$(in_admin sh -c 'cat tests/agent_evals/requirements.txt ava_bot/harness/requirements.txt | sha256sum | cut -c1-16') \
    || fail "The evaluation requirements could not be read inside admin_ui."
if [[ "$dry" -eq 0 ]]; then
    # Admin's own packages stay visible (--system-site-packages); the eval requirements go on top.
    if ! in_admin test -f "$venv/.requirements-$stamp"; then
        echo "Installing the evaluation requirements into $venv."
        in_admin python3 -m venv --system-site-packages "$venv" || fail "The evaluation venv could not be created."
        in_admin "$venv/bin/python" -m pip install --quiet --disable-pip-version-check \
            -r tests/agent_evals/requirements.txt || fail "The evaluation requirements could not be installed."
        in_admin sh -c "rm -f '$venv'/.requirements-* && touch '$venv/.requirements-$stamp'"
    fi
    python="$venv/bin/python"
else
    # A dry run creates nothing: Admin's own Python checks what the live run would need.
    python=python3
fi

in_admin env PYTHONPATH="$project:/app" "$python" -m tests.agent_evals.run --check ${passthrough[@]+"${passthrough[@]}"} \
    || fail "The live run would not work yet; fix the items above."
out="data/agent-evals/live-$(date -u +%Y%m%dT%H%M%SZ).json"
if [[ "$dry" -eq 1 ]]; then
    echo "Dry run ok: a live run would call the model with k=$k and write $out."
    exit 0
fi
in_admin env PYTHONPATH="$project:/app" AVA_EVAL_LIVE=1 "$python" -m tests.agent_evals.run --live --k "$k" \
    --out "$out" ${passthrough[@]+"${passthrough[@]}"}

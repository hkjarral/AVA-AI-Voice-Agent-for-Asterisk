#!/usr/bin/env bash
set -euo pipefail

PROJECT_ROOT="${PROJECT_ROOT:-/app/project}"
while [ "${PROJECT_ROOT}" != "/" ] && [ "${PROJECT_ROOT%/}" != "${PROJECT_ROOT}" ]; do
  PROJECT_ROOT="${PROJECT_ROOT%/}"
done
JOB_ID="${AAVA_UPDATE_JOB_ID:-}"
MODE="${AAVA_UPDATE_MODE:-run}" # run|plan|rollback
INCLUDE_UI="${AAVA_UPDATE_INCLUDE_UI:-false}" # true|false
REMOTE="${AAVA_UPDATE_REMOTE:-origin}"
REF="${AAVA_UPDATE_REF:-main}"
CHECKOUT="${AAVA_UPDATE_CHECKOUT:-false}" # true|false
LOCAL_CHANGES="${AAVA_UPDATE_LOCAL_CHANGES:-ask}" # ask|retain|overwrite|abort
ROLLBACK_FROM_JOB="${AAVA_UPDATE_ROLLBACK_FROM_JOB:-}"
FORCE_ACTIVE_CALLS="${AAVA_UPDATE_FORCE_ACTIVE_CALLS:-false}" # true|false
UPDATE_CLI_HOST="${AAVA_UPDATE_UPDATE_CLI_HOST:-true}" # true|false
CLI_INSTALL_PATH="${AAVA_UPDATE_CLI_INSTALL_PATH:-}" # optional absolute host path
# D133: rollback never installs ava_bot or ava_agent; installed ones are refreshed last.
OPTIONAL_SERVICES_RULE="An upgrade never installs optional services. Installed AVA Bot is rebuilt last, after AVA is healthy; if that fails, AVA keeps working and the AVA Bot page offers Retry."
BUILD_CLI_FROM_SOURCE="${AAVA_UPDATE_BUILD_CLI_FROM_SOURCE:-false}" # true|false
KEEP_JOB_LOGS="${AAVA_UPDATE_KEEP_JOB_LOGS:-10}" # keep last N job logs
COMPOSE_BUILD_HELPER="${AAVA_COMPOSE_BUILD_HELPER:-/usr/local/bin/aava-compose-build}"

drop_to_project_owner() {
  if [ "$(id -u)" -ne 0 ] || [ ! -d "${PROJECT_ROOT}" ]; then
    return 0
  fi

  # Refuse this before the root-owned-checkout return. Non-root-owned checkouts
  # fail closed below instead of performing updater-state writes as root.
  if [ -L "${PROJECT_ROOT}/.agent" ]; then
    echo "ERR: refusing to repair symlinked updater state: ${PROJECT_ROOT}/.agent" >&2
    return 2
  fi

  local project_uid project_gid git_dir git_common_dir
  local git_metadata_root git_metadata_path git_metadata_uid
  local agent_metadata_path agent_metadata_uid
  local tracked_list tracked_relative tracked_path tracked_parent tracked_uid
  local socket_gid user_name user_home primary_group socket_group parent_dir
  local -a git_metadata_roots=()
  project_uid="$(stat -c '%u' "${PROJECT_ROOT}")"
  project_gid="$(stat -c '%g' "${PROJECT_ROOT}")"
  if [ "${project_uid}" = "0" ]; then
    return 0
  fi

  # Do not repair checkout-owned updater state with root privileges. The project
  # owner can replace .agent while this container is running, so a point-in-time
  # symlink check cannot make later privileged mkdir/chown operations safe. An
  # absent directory will be created after the project-owner re-exec; unsafe or
  # legacy mixed-owned state must use the documented host-CLI recovery.
  if [ -e "${PROJECT_ROOT}/.agent" ]; then
    if [ ! -d "${PROJECT_ROOT}/.agent" ]; then
      echo "ERR: refusing non-directory updater state: ${PROJECT_ROOT}/.agent; use host CLI recovery" >&2
      return 2
    fi
    if ! agent_metadata_path="$(find "${PROJECT_ROOT}/.agent" ! -uid "${project_uid}" -print -quit)"; then
      echo "ERR: cannot inspect updater state ownership; use host CLI recovery" >&2
      return 2
    fi
    if [ -n "${agent_metadata_path}" ]; then
      agent_metadata_uid="$(stat -c '%u' "${agent_metadata_path}" 2>/dev/null || true)"
      echo "ERR: checkout owner UID ${project_uid} differs from updater state owner UID ${agent_metadata_uid:-unknown} at ${agent_metadata_path}; use host CLI recovery" >&2
      return 2
    fi
  fi

  # The checkout root and individual Git metadata entries can have different
  # owners after an older root-run update or a bounded Admin UI permission
  # repair. Checking only the .git directory misses files such as FETCH_HEAD,
  # which `git fetch` must overwrite. Fail closed into host-CLI recovery instead
  # of running project-controlled updater state operations as root.
  if [ -e "${PROJECT_ROOT}/.git" ]; then
    if ! git_dir="$(
      git -c safe.directory="${PROJECT_ROOT}" -C "${PROJECT_ROOT}" \
        rev-parse --absolute-git-dir 2>/dev/null
    )" || [ -z "${git_dir}" ]; then
      echo "ERR: cannot resolve the checkout Git directory; use host CLI recovery" >&2
      return 2
    fi
    if ! git_common_dir="$(
      git -c safe.directory="${PROJECT_ROOT}" -C "${PROJECT_ROOT}" \
        rev-parse --path-format=absolute --git-common-dir 2>/dev/null
    )" || [ -z "${git_common_dir}" ]; then
      echo "ERR: cannot resolve the checkout common Git directory; use host CLI recovery" >&2
      return 2
    fi
    git_metadata_roots=("${git_dir}")
    if [ "${git_common_dir}" != "${git_dir}" ]; then
      git_metadata_roots+=("${git_common_dir}")
    fi

    for git_metadata_root in "${git_metadata_roots[@]}"; do
      if ! git_metadata_path="$(find "${git_metadata_root}" ! -uid "${project_uid}" -print -quit)"; then
        echo "ERR: cannot inspect Git metadata ownership at ${git_metadata_root}; use host CLI recovery" >&2
        return 2
      fi
      if [ -n "${git_metadata_path}" ]; then
        git_metadata_uid="$(stat -c '%u' "${git_metadata_path}" 2>/dev/null || true)"
        echo "ERR: checkout owner UID ${project_uid} differs from Git metadata owner UID ${git_metadata_uid:-unknown} at ${git_metadata_path}; use host CLI recovery" >&2
        return 2
      fi
    done
  fi

  # Legacy root-run deployments can leave tracked source files or their parent
  # directories owned by another UID even after .git is repaired. Detect only
  # Git-tracked paths here; untracked runtime/operator data is intentionally out
  # of scope and must never be recursively chowned by the updater container.
  if ! tracked_list="$(mktemp)"; then
    echo "ERR: cannot create tracked ownership scan; use host CLI recovery" >&2
    return 2
  fi
  if ! git -c safe.directory="${PROJECT_ROOT}" -C "${PROJECT_ROOT}" \
    ls-files -z >"${tracked_list}"; then
    rm -f -- "${tracked_list}"
    echo "ERR: cannot enumerate tracked checkout paths; use host CLI recovery" >&2
    return 2
  fi
  while IFS= read -r -d '' tracked_relative; do
    tracked_path="${PROJECT_ROOT}/${tracked_relative}"
    tracked_parent="${tracked_path%/*}"
    while [ "${tracked_parent}" != "${PROJECT_ROOT}" ]; do
      if [ -L "${tracked_parent}" ]; then
        rm -f -- "${tracked_list}"
        echo "ERR: tracked parent ${tracked_parent} is a symlink; inspect the checkout before retrying" >&2
        return 2
      fi
      if [ -e "${tracked_parent}" ]; then
        tracked_uid="$(stat -c '%u' "${tracked_parent}" 2>/dev/null || true)"
        if [ "${tracked_uid}" != "${project_uid}" ]; then
          rm -f -- "${tracked_list}"
          echo "ERR: checkout owner UID ${project_uid} differs from tracked parent owner UID ${tracked_uid:-unknown} at ${tracked_parent}; use host CLI recovery" >&2
          return 2
        fi
      fi
      tracked_parent="${tracked_parent%/*}"
    done
    if [ -e "${tracked_path}" ] || [ -L "${tracked_path}" ]; then
      tracked_uid="$(stat -c '%u' "${tracked_path}" 2>/dev/null || true)"
      if [ "${tracked_uid}" != "${project_uid}" ]; then
        rm -f -- "${tracked_list}"
        echo "ERR: checkout owner UID ${project_uid} differs from tracked path owner UID ${tracked_uid:-unknown} at ${tracked_path}; use host CLI recovery" >&2
        return 2
      fi
    fi
  done <"${tracked_list}"
  rm -f -- "${tracked_list}"

  primary_group="$(getent group "${project_gid}" 2>/dev/null | cut -d: -f1 | head -n 1 || true)"
  if [ -z "${primary_group}" ]; then
    primary_group="aava-project-${project_gid}"
    groupadd -g "${project_gid}" "${primary_group}"
  fi

  user_name="$(getent passwd "${project_uid}" 2>/dev/null | cut -d: -f1 | head -n 1 || true)"
  if [ -z "${user_name}" ]; then
    user_name="aava-updater-${project_uid}"
    useradd --no-create-home -u "${project_uid}" -g "${project_gid}" -s /bin/bash "${user_name}"
  fi
  user_home="$(mktemp -d /tmp/aava-updater-home.XXXXXXXXXX)"
  chown "${project_uid}:${project_gid}" "${user_home}"
  chmod 0700 "${user_home}"

  if [ -S /var/run/docker.sock ]; then
    socket_gid="$(stat -c '%g' /var/run/docker.sock)"
    if [ "${socket_gid}" != "${project_gid}" ]; then
      socket_group="$(getent group "${socket_gid}" 2>/dev/null | cut -d: -f1 | head -n 1 || true)"
      if [ -z "${socket_group}" ]; then
        socket_group="aava-docker-${socket_gid}"
        groupadd -g "${socket_gid}" "${socket_group}"
      fi
      usermod -aG "${socket_group}" "${user_name}"
    fi
  fi

  # Docker creates the bind target at the host's absolute path. Image-owned
  # ancestors such as /root may not be traversable by the project UID even when
  # the mounted checkout itself is. Grant execute-only traversal inside this
  # short-lived updater container before dropping privileges.
  parent_dir="$(dirname "${PROJECT_ROOT}")"
  while [ "${parent_dir}" != "/" ]; do
    if ! gosu "${user_name}" test -x "${parent_dir}"; then
      chmod a+x "${parent_dir}" || {
        echo "ERR: cannot make updater mount parent traversable: ${parent_dir}; use host CLI recovery" >&2
        return 2
      }
    fi
    parent_dir="$(dirname "${parent_dir}")"
  done

  exec gosu "${user_name}" /usr/bin/env HOME="${user_home}" "$0" "$@"
}

drop_to_project_owner "$@"

UPDATES_DIR="${PROJECT_ROOT}/.agent/updates"
JOBS_DIR="${UPDATES_DIR}/jobs"
BIN_DIR="${PROJECT_ROOT}/.agent/bin"
AGENT_BIN="${BIN_DIR}/agent"
BUILTIN_AGENT="/usr/local/bin/agent"
BACKUP_DIR_REL=".agent/update-backups/${JOB_ID}"

now_iso() { date -u +"%Y-%m-%dT%H:%M:%SZ"; }

# Pin the selection in the parent shell. Check the live labels and files again
# before every operation, including after checking out the historical source.
bind_compose_selection() {
  local selected arg
  selected="$("${BUILTIN_AGENT}" update-compose-args --project-root "${PROJECT_ROOT}")" || return 1
  selected="$(jq -ce --arg root "${PROJECT_ROOT}" '
    select(type == "array" and length >= 7 and
           .[0:4] == ["compose","--project-directory",$root,"-p"] and .[5] == "-f" and
           all(.[]; type == "string" and length > 0 and (explode | all(. >= 32))))' <<<"${selected}")" || return 1
  if [ -n "${compose_selection:-}" ] && [ "${compose_selection}" != "${selected}" ]; then
    echo "ERR: the installation’s Compose selection changed; inspect the current stack before trying again" >&2
    return 1
  fi
  compose_selection="${selected}"
  compose_args=()
  while IFS= read -r arg; do compose_args+=("${arg}"); done < <(jq -r '.[]' <<<"${selected}")
}

compose_selection_sha() {
  printf '%s' "${compose_selection}" | sha256sum | cut -d' ' -f1
}

bound_compose() {
  bind_compose_selection || return 1
  docker "${compose_args[@]}" "$@"
}

bound_compose_build() {
  bind_compose_selection || return 1
  "${COMPOSE_BUILD_HELPER}" "${compose_args[@]:1}" "$@"
}

compose_existing_services() {
  bound_compose ps --services --all
}

compose_running_services() {
  bound_compose ps --services --status running
}

ensure_dirs() {
  mkdir -p "${JOBS_DIR}" "${BIN_DIR}"
}

prune_job_logs() {
  local keep="${KEEP_JOB_LOGS}"
  if ! [[ "${keep}" =~ ^[0-9]+$ ]]; then
    keep=10
  fi
  if [ "${keep}" -lt 1 ]; then
    keep=1
  fi

  # Only prune log files; keep job state JSON and backups for operator recovery.
  mapfile -t logs < <(ls -1t "${JOBS_DIR}"/*.log 2>/dev/null || true)
  if [ "${#logs[@]}" -le "${keep}" ]; then
    return 0
  fi

  for ((i=keep; i<${#logs[@]}; i++)); do
    rm -f "${logs[$i]}" >/dev/null 2>&1 || true
  done
}

# Coordinate startup with the Web reservation/cancellation lease. Keep it until
# this runner exits; a delayed restart must inspect cancellation before writes.
guard_cancelled_job() {
  local state_file="${JOBS_DIR}/${JOB_ID}.json"
  if [ -f "${state_file}" ]; then
    local state
    if ! state="$(jq -er '.status | strings' "${state_file}")"; then
      echo "ERR: cannot verify this job record; refusing runner restart" >&2
      return 2
    fi
    if [ "${state}" = "cancelled" ]; then
      echo "ERR: this update job was cancelled. 1. Open System → Updates → Recent Runs. 2. Review the earlier update that saved your backup, or preview a new update." >&2
      return 2
    fi
  fi
}

acquire_job_control() {
  local lease="${UPDATES_DIR}/control.lock"
  if [ ! -e "${lease}" ]; then
    (umask 0007; set -o noclobber; : > "${lease}") 2>/dev/null || true
  fi
  exec 201<"${lease}"
  flock -x 201
  guard_cancelled_job
}

acquire_update_lock() {
  exec 200>"${UPDATES_DIR}/update.lock"
  if ! flock -n 200; then
    echo "ERR: another agent update or rollback is already running" >&2
    return 2
  fi
  printf 'pid=%s started_at=%s\n' "$$" "$(now_iso)" >&200
}

is_truthy() {
  case "$(printf '%s' "${1:-}" | tr '[:upper:]' '[:lower:]')" in
    1|true|yes|on) return 0 ;;
    *) return 1 ;;
  esac
}

query_ai_engine_active_calls() {
  # -i is required because the probe script is supplied on stdin. Without it,
  # python receives an empty program and exits successfully with no count.
  docker exec -i "$1" python3 - <<'PY'
import json
import os
import sys
import urllib.request


def add_port(candidates, raw):
    try:
        port = int(str(raw).strip())
    except Exception:
        return
    if 1 <= port <= 65535 and port not in candidates:
        candidates.append(port)


ports = []
add_port(ports, os.getenv("HEALTH_BIND_PORT", ""))
try:
    import yaml
    for path in ("/app/config/ai-agent.local.yaml", "/app/config/ai-agent.yaml"):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                cfg = yaml.safe_load(fh) or {}
            add_port(ports, (cfg.get("health") or {}).get("port"))
        except Exception:
            pass
except Exception:
    pass
add_port(ports, 15000)

last_error = ""
for port in ports:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/sessions/stats", timeout=3) as resp:
            payload = json.load(resp)
        count = payload.get("active_calls", payload.get("active_sessions"))
        if isinstance(count, bool) or not isinstance(count, (int, float)) or count < 0 or int(count) != count:
            raise ValueError("missing or invalid active-call count")
        print(int(count))
        sys.exit(0)
    except Exception as exc:
        last_error = str(exc)

print(f"ERROR:{last_error}")
sys.exit(2)
PY
}

guard_rollback_active_calls() {
  local local_ai_changes="${1:-false}"
  if is_truthy "${FORCE_ACTIVE_CALLS}"; then
    echo "==> Active-call guard bypassed by override" >&2
    return 0
  fi

  local engine state project
  if ! engine="$(bound_compose ps --all -q ai_engine)" || ! [[ "${engine}" =~ ^[a-f0-9]{64}$ ]]; then
    if [ "${local_ai_changes}" = true ]; then
      echo "ERR: cannot verify remote active calls on an inference-only host; drain every remote engine before using the explicit active-call override" >&2
    else
      echo "ERR: cannot identify exactly one AI Engine for this installation; check the Compose project and running services before rollback" >&2
    fi
    return 1
  fi
  project="${compose_args[4]}"
  state="$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}} {{index .Config.Labels "com.docker.compose.service"}} {{.State.Status}} {{.State.Running}} {{.State.Paused}} {{.State.Restarting}} {{.State.Pid}}' "${engine}")" || return 1
  case "${state}" in
    "${project} ai_engine exited false false false 0"|"${project} ai_engine created false false false 0") return 0 ;;
  esac
  if ! [[ "${state}" =~ ^"${project}"[[:space:]]ai_engine[[:space:]]running[[:space:]]true[[:space:]]false[[:space:]]false[[:space:]][1-9][0-9]*$ ]]; then
    echo "ERR: cannot verify the selected AI Engine's ownership or runtime state; inspect it before retrying rollback" >&2
    return 1
  fi

  local output rc
  set +e
  output="$(query_ai_engine_active_calls "${engine}" 2>&1)"
  rc=$?
  set -e

  if [ "${rc}" -ne 0 ]; then
    echo "ERR: unable to check active calls before rollback service changes: ${output}; retry when the AI Engine is reachable or set AAVA_UPDATE_FORCE_ACTIVE_CALLS=true to override" >&2
    return 1
  fi

  local active_calls
  active_calls="$(printf '%s\n' "${output}" | tail -n 1 | tr -d '[:space:]')"
  if ! [[ "${active_calls}" =~ ^[0-9]+$ ]]; then
    echo "ERR: unable to parse active-call count before rollback service changes: ${output}; retry after correcting the health response or set AAVA_UPDATE_FORCE_ACTIVE_CALLS=true to override" >&2
    return 1
  fi

  if [ "${active_calls}" -gt 0 ]; then
    echo "ERR: refusing to rollback while ${active_calls} active call(s) are in progress; retry after calls complete or enable the active-call override" >&2
    return 1
  fi
}

install_agent_if_needed() {
  # Prefer the baked-in agent binary from the updater image (built from the repo's cli/).
  if [ -x "${BUILTIN_AGENT}" ]; then
    return
  fi

  if [ -x "${AGENT_BIN}" ]; then
    return
  fi

  if [ ! -f "${PROJECT_ROOT}/scripts/install-cli.sh" ]; then
    echo "ERR: missing ${PROJECT_ROOT}/scripts/install-cli.sh (project not mounted?)" >&2
    exit 2
  fi

  echo "Installing agent CLI into ${BIN_DIR}..." >&2
  INSTALL_DIR="${BIN_DIR}" bash "${PROJECT_ROOT}/scripts/install-cli.sh" >&2
}

sync_agent_cli() {
  # Goal: ensure a project-local CLI exists at `./.agent/bin/agent` after UI-driven updates
  # so operators (and future UI jobs) can rely on a recent binary without SSHing to reinstall.
  mkdir -p "${BIN_DIR}"

  echo "==> Updating agent CLI (project-local)..." >&2

  if [ -x "${BUILTIN_AGENT}" ]; then
    cp -f "${BUILTIN_AGENT}" "${AGENT_BIN}" || true
    chmod +x "${AGENT_BIN}" || true
  fi

  if [ "${BUILD_CLI_FROM_SOURCE}" = "true" ]; then
    # Optional heavy path: build from updated source using Docker + golang image.
    ver="$(git -c safe.directory="${PROJECT_ROOT}" describe --tags --always --dirty 2>/dev/null || echo "dev")"
    bt="$(date -u +"%Y-%m-%dT%H:%M:%SZ")"

    local artifact_build=false
    set +e
    if [ -f "${PROJECT_ROOT}/scripts/build_prepare8_identity.py" ] \
      && [ -f "${PROJECT_ROOT}/updater/Dockerfile" ] \
      && awk '$0 == "FROM scratch AS cli-artifact" { found=1 } END { exit !found }' "${PROJECT_ROOT}/updater/Dockerfile"; then
      # Build/export the reviewed identity-producing stage; never rewrite source assets.
      artifact_build=true
      local artifact_dir source_commit cli_version build_platform
      artifact_dir="$(mktemp -d "${TMPDIR:-/tmp}/aava-cli-artifact.XXXXXXXX")"
      rc=$?
      if [ "${rc}" -eq 0 ]; then
        cli_version="$(python3 "${PROJECT_ROOT}/scripts/build_prepare8_identity.py" --root "${PROJECT_ROOT}" --print-source-release)" \
          && source_commit="$(git -c safe.directory="${PROJECT_ROOT}" rev-parse --verify 'HEAD^{commit}')" \
          && build_platform="$(docker version --format '{{.Server.Os}}/{{.Server.Arch}}')" \
          && [[ "${build_platform}" = linux/amd64 || "${build_platform}" = linux/arm64 ]] \
          && "${COMPOSE_BUILD_HELPER}" --docker-build --platform "${build_platform}" \
            --target cli-artifact --output "type=local,dest=${artifact_dir}" \
            --build-arg "AAVA_CLI_VERSION=${cli_version}" \
            --build-arg "AAVA_SOURCE_SHA=${source_commit}" \
            -f "${PROJECT_ROOT}/updater/Dockerfile" "${PROJECT_ROOT}" \
          && [ -f "${artifact_dir}/agent" ] && [ ! -L "${artifact_dir}/agent" ] \
          && install -m 0755 "${artifact_dir}/agent" "${AGENT_BIN}"
        rc=$?
        rm -rf -- "${artifact_dir}"
      fi
    else
      # Historical targets lack the identity stage; keep their existing build path.
      docker run --rm \
        --user "$(id -u):$(id -g)" \
        -v "${PROJECT_ROOT}:/src" \
        -w /src/cli \
        -e HOME=/tmp \
        -e GOCACHE=/tmp/go-build \
        -e GOMODCACHE=/tmp/go-mod \
        -e AAVA_CLI_VERSION="${ver}" \
        -e AAVA_BUILD_TIME="${bt}" \
        golang:1.26-bookworm \
        bash -c "go mod download && CGO_ENABLED=0 go build -buildvcs=false -ldflags \"-X main.version='\$AAVA_CLI_VERSION' -X main.buildTime='\$AAVA_BUILD_TIME'\" -o /src/.agent/bin/agent ./cmd/agent"
      rc=$?
    fi
    set -e

    if [ "${rc}" -ne 0 ]; then
      echo "WARN: failed to build agent CLI from updated source; keeping bundled agent binary" >&2
      if [ "${artifact_build}" = true ]; then
        echo "HINT: Verify Docker 23+ and local output support in the selected BuildKit builder, then retry the CLI build." >&2
      fi
      if [ -x "${BUILTIN_AGENT}" ]; then
        cp -f "${BUILTIN_AGENT}" "${AGENT_BIN}" || true
        chmod +x "${AGENT_BIN}" || true
      fi
    else
      chmod +x "${AGENT_BIN}" 2>/dev/null || true
    fi
  fi

  if [ "${UPDATE_CLI_HOST}" != "true" ]; then
    echo "==> Skipping agent CLI update on host (disabled)..." >&2
    return 0
  fi

  host_agent_is_aava() {
    local host_path="$1"
    local host_dir
    local host_base
    host_dir="$(dirname "${host_path}")"
    host_base="$(basename "${host_path}")"

    docker run --rm \
      -v "${host_dir}:/hostdir:ro" \
      debian:bookworm-slim \
      bash -lc "/hostdir/${host_base} version 2>/dev/null | head -n 1 | grep -q 'Asterisk AI Voice Agent CLI'" \
      >/dev/null 2>&1
  }

  host_install_agent_to() {
    local host_path="$1"
    local host_dir
    local host_base
    host_dir="$(dirname "${host_path}")"
    host_base="$(basename "${host_path}")"

    docker run --rm \
      -v "${PROJECT_ROOT}:/src:ro" \
      -v "${host_dir}:/hostdir" \
      debian:bookworm-slim \
      bash -lc "install -m 0755 /src/.agent/bin/agent /hostdir/${host_base}"
  }

  # Prefer updating an existing, verified install path. If none is detected, install to /usr/local/bin/agent.
  local requested_path
  requested_path="$(echo "${CLI_INSTALL_PATH}" | xargs || true)"

  local target_path=""
  local conflicts=()

  if [ -n "${requested_path}" ]; then
    if [[ "${requested_path}" != /* ]]; then
      echo "WARN: invalid AAVA_UPDATE_CLI_INSTALL_PATH (must be absolute): ${requested_path}" >&2
      echo "WARN: skipping host agent CLI update (continuing)" >&2
      return 0
    fi
    target_path="${requested_path}"
  else
    for p in /usr/local/bin/agent /usr/bin/agent /bin/agent; do
      if host_agent_is_aava "${p}"; then
        target_path="${p}"
        break
      fi
      # If the file exists but doesn't look like our CLI, record it so we can avoid overwriting silently.
      set +e
      docker run --rm -v "$(dirname "${p}"):/hostdir:ro" debian:bookworm-slim bash -lc "test -f /hostdir/$(basename "${p}")" >/dev/null 2>&1
      exists_rc=$?
      set -e
      if [ "${exists_rc}" -eq 0 ]; then
        conflicts+=("${p}")
      fi
    done
  fi

  if [ -z "${target_path}" ]; then
    if [ "${#conflicts[@]}" -gt 0 ]; then
      echo "WARN: found an existing 'agent' binary on host that is not AAVA CLI: ${conflicts[*]}" >&2
      echo "HINT: set a custom install path (Update agent CLI → custom path) to avoid overwriting unknown binaries." >&2
      echo "==> Skipping host agent CLI update (continuing)" >&2
      return 0
    fi
    target_path="/usr/local/bin/agent"
  fi

  echo "==> Updating agent CLI on host: ${target_path} (best-effort)..." >&2
  set +e
  host_install_agent_to "${target_path}"
  _rc2=$?
  set -e
  if [ "${_rc2}" -ne 0 ]; then
    echo "WARN: failed to install/update agent CLI at ${target_path} on host (continuing)" >&2
    if [ -z "${requested_path}" ]; then
      echo "HINT: set a custom install path (Update agent CLI → custom path) if your host doesn't use /usr/local/bin/agent." >&2
    fi
  fi
}

read_update_interruption_facts() {
  # Publish only bounded facts through the existing readable job result. The
  # private journal and its command remain private to the checkout-owner CLI.
  python3 - "${PROJECT_ROOT}" "${AAVA_UPDATE_RESOLVED_SHA:-}" <<'PY'
import json, os, re, stat, subprocess, sys
from pathlib import Path
fds=[]
def identity(s):
    return (s.st_dev,s.st_ino,s.st_mode,s.st_uid,s.st_gid,s.st_nlink,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
def unique(rows):
    result={}
    for k,v in rows:
        if k in result:raise ValueError
        result[k]=v
    return result
try:
    root,target=Path(sys.argv[1]),sys.argv[2]
    if not root.is_absolute() or re.fullmatch('[a-f0-9]{40}',target) is None:raise ValueError
    fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW);fds.append(fd)
    edges=[]
    for name in ('.agent','updates'):
        before=os.stat(name,dir_fd=fd,follow_symlinks=False)
        if not stat.S_ISDIR(before.st_mode) or before.st_mode&2:raise ValueError
        child=os.open(name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd);fds.append(child)
        if identity(before)!=identity(os.fstat(child)):raise ValueError
        edges.append((fd,name,child,before));fd=child
    name='pending-docker.json';before=os.stat(name,dir_fd=fd,follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_size>16384 or before.st_uid!=os.geteuid() or before.st_mode&0o077:raise ValueError
    file=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd);fds.append(file)
    if identity(before)!=identity(os.fstat(file)):raise ValueError
    value=json.loads(os.read(file,16385),object_pairs_hook=unique)
    if type(value.get('version')) is not int or value['version']!=1 or value.get('target_sha')!=target:raise ValueError
    if not isinstance(value.get('base_sha'),str) or re.fullmatch('[a-f0-9]{40}',value['base_sha']) is None:raise ValueError
    known={value['base_sha'],target}
    for key in ('checkout_sha','actual_sha'):
        saved=value.get(key)
        if saved not in (None,'') and (not isinstance(saved,str) or re.fullmatch('[a-f0-9]{40}',saved) is None):raise ValueError
    if value.get('checkout_sha'):known.add(value['checkout_sha'])
    pending={}
    for key in ('rebuild','restart'):
        rows=value.get(key)
        if not isinstance(rows,list) or len(rows)>3 or any(type(x) is not str or x not in ('ai_engine','admin_ui','local_ai_server') for x in rows) or len(rows)!=len(set(rows)):raise ValueError
        pending[key]=rows
    env={k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_OPTIONAL_LOCKS='0',GIT_CONFIG_NOSYSTEM='1',GIT_CONFIG_GLOBAL=os.devnull)
    head=subprocess.run(['git','-c','safe.directory='+str(root),'--git-dir='+str(root/'.git'),'--work-tree='+str(root),'rev-parse','--verify','HEAD'],capture_output=True,text=True,timeout=3,env=env)
    actual=head.stdout.strip()
    # A killed CLI cannot run its deferred actual_sha writer. Fresh bound HEAD
    # is authoritative only at a revision already owned by this pending update.
    if head.returncode or actual not in known:raise ValueError
    if identity(before)!=identity(os.fstat(file)) or identity(before)!=identity(os.stat(name,dir_fd=fd,follow_symlinks=False)):raise ValueError
    for parent,name,child,metadata in edges:
        if identity(metadata)!=identity(os.fstat(child)) or identity(metadata)!=identity(os.stat(name,dir_fd=parent,follow_symlinks=False)):raise ValueError
    if identity(os.fstat(fds[0]))!=identity(root.lstat()):raise ValueError
    print(json.dumps(dict(schema_version=1,target_commit=target,source_before=value['base_sha'],source_after=actual,pending_docker=pending,journal_identity=[str(x) for x in identity(before)])))
except Exception:
    print('null')
finally:
    for fd in reversed(fds):os.close(fd)
PY
}

write_job_state() {
  local status="$1" # running|success|failed
  local exit_code="${2:-}"
  local state_file="${JOBS_DIR}/${JOB_ID}.json"

  local patch interruption_facts=null
  if [ "${status}" = failed ] || [ "${status}" = validation_failed ]; then
    interruption_facts="$(read_update_interruption_facts)" || interruption_facts=null
  fi
  patch="$(jq -n \
    --argjson interrupted_update_facts "${interruption_facts}" \
    --arg job_id "${JOB_ID}" \
    --arg status "${status}" \
    --arg started_at "${JOB_STARTED_AT:-}" \
    --arg finished_at "${JOB_FINISHED_AT:-}" \
    --arg include_ui "${INCLUDE_UI}" \
    --arg exit_code "${exit_code}" \
    --arg log_path "${JOB_LOG_PATH:-}" \
    '{
      job_id: $job_id,
      interrupted_update_facts: $interrupted_update_facts,
      status: $status,
      started_at: $started_at,
      finished_at: $finished_at,
      include_ui: ($include_ui == "true"),
      exit_code: (if $exit_code == "" then null else ($exit_code|tonumber) end),
      log_path: (if $log_path == "" then null else $log_path end),
      heartbeat_at: (now | todate)
    }')"

  if [ -f "${state_file}" ]; then
    jq -s '.[0] * .[1]' "${state_file}" <(echo "${patch}") > "${state_file}.tmp"
  else
    echo "${patch}" > "${state_file}.tmp"
  fi

  mv "${state_file}.tmp" "${state_file}"
}

run_plan() {
  install_agent_if_needed

  if [ -x "${BUILTIN_AGENT}" ]; then
    exec "${BUILTIN_AGENT}" update --self-update=false --plan --plan-json --remote="${REMOTE}" --ref="${REF}" --checkout="${CHECKOUT}" --include-ui="${INCLUDE_UI}" --local-changes="${LOCAL_CHANGES}"
  fi
  exec "${AGENT_BIN}" update --self-update=false --plan --plan-json --remote="${REMOTE}" --ref="${REF}" --checkout="${CHECKOUT}" --include-ui="${INCLUDE_UI}" --local-changes="${LOCAL_CHANGES}"
}

# Check the recorded immutable commit, never merely a still-existing branch name.
verify_rollback_source() {
  local branch="$1" expected="$2" require_head="${3:-false}" actual head
  rollback_refusal_text() {
    local kind="$1" source_id="${ROLLBACK_FROM_JOB:-}"
    if [ -r /usr/local/lib/aava-rollback-guidance.py ] \
      && python3 /usr/local/lib/aava-rollback-guidance.py "${PROJECT_ROOT}" "${source_id}" "${kind}" 2>/dev/null; then
      return 0
    fi
    if ! [[ "${source_id}" =~ ^[0-9a-f]{32}$ ]]; then source_id="shown in Updates"; fi
    printf '%s\n' 'AVA cannot verify this backup version, so it will not restore it.' \
      '1. Open Updates and use Rollback on the newest update if offered. If unavailable, do not choose an older backup.' \
      "2. Keep this backup and contact support with job ID ${source_id}."
  }
  if ! [[ "${expected}" =~ ^[0-9a-f]{40}$ ]] \
    || ! [[ "${branch}" =~ ^[A-Za-z0-9_][A-Za-z0-9_./-]{0,199}$ ]] \
    || ! git -c safe.directory="${PROJECT_ROOT}" -C "${PROJECT_ROOT}" check-ref-format "refs/heads/${branch}" >/dev/null 2>&1; then
    rollback_refusal_text missing >&2
    return 2
  fi
  actual="$(git -c safe.directory="${PROJECT_ROOT}" -C "${PROJECT_ROOT}" rev-parse --verify "refs/heads/${branch}^{commit}" 2>/dev/null)" || actual=""
  if ! [[ "${actual}" =~ ^[0-9a-f]{40}$ ]]; then
    rollback_refusal_text unavailable >&2
    return 2
  fi
  if [ "${actual}" != "${expected}" ]; then
    rollback_refusal_text mismatch >&2
    return 2
  fi
  if [ "${require_head}" = "true" ]; then
    head="$(git -c safe.directory="${PROJECT_ROOT}" -C "${PROJECT_ROOT}" rev-parse --verify HEAD 2>/dev/null)" || head=""
    if [ "${head}" != "${expected}" ]; then
      rollback_refusal_text head >&2
      return 2
    fi
  fi
}

read_update_runtime_snapshot() {
  python3 /usr/local/lib/aava-update-runtime-evidence.py "$1" "${PROJECT_ROOT}" "${compose_selection}" 2>/dev/null
}

run_update() {
  if [ -z "${JOB_ID}" ]; then
    echo "ERR: AAVA_UPDATE_JOB_ID is required for run mode" >&2
    exit 2
  fi

  acquire_job_control || exit 2
  # Fence an explicitly approved failed-build retry before branches or job
  # metadata are changed. The actual CLI repeats it under the runtime lock.
  if [ -n "${AAVA_UPDATE_RETRY_BINDING:-}" ]; then
    local retry_check_output
    if retry_check_output="$("${BUILTIN_AGENT}" update-retry-check 2>&1)"; then
      :
    else
      # The API already reserved this exact retry. A late refusal is terminal,
      # not an abandoned starting job, and changes no branch/source/build.
      JOB_STARTED_AT="$(jq -r '.started_at // empty' "${JOBS_DIR}/${JOB_ID}.json")"
      JOB_FINISHED_AT="$(now_iso)"
      JOB_LOG_PATH="${JOBS_DIR}/${JOB_ID}.log"
      printf '%s\n' "${retry_check_output}" > "${JOB_LOG_PATH}"
      write_job_state "failed" "2"
      jq --arg reason "${retry_check_output:0:4000}" '. + {failed_stage:"retry_precheck",failure_reason:$reason}' \
        "${JOBS_DIR}/${JOB_ID}.json" > "${JOBS_DIR}/${JOB_ID}.json.tmp" \
        && mv "${JOBS_DIR}/${JOB_ID}.json.tmp" "${JOBS_DIR}/${JOB_ID}.json"
      exit 2
    fi
  fi

  JOB_STARTED_AT="$(now_iso)"
  export JOB_STARTED_AT

  JOB_LOG_PATH="${JOBS_DIR}/${JOB_ID}.log"
  export JOB_LOG_PATH

  # Snapshot pre-update HEAD so operators can rollback manually if needed.
  pre_sha="$(git -c safe.directory="${PROJECT_ROOT}" rev-parse HEAD 2>/dev/null || true)"
  pre_branch="$(git -c safe.directory="${PROJECT_ROOT}" rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
  if [ "${pre_branch}" = "HEAD" ] || [ -z "${pre_branch}" ]; then
    pre_branch="detached"
  fi

  pre_update_branch="aava-pre-update-${JOB_ID}"
  if [ -z "${AAVA_UPDATE_RETRY_BINDING:-}" ]; then
    git -c safe.directory="${PROJECT_ROOT}" branch -f "${pre_update_branch}" HEAD >/dev/null 2>&1 || true
  fi
  # Retry's fresh recovery anchor is created by Go only after its exact
  # expected-state checks and active-call gate hold under the runtime lock.

  # Capture desired runtime state before the update can stop or remove a
  # container. Rollback must not infer this state from a partially updated
  # stack because a previously running optional service may then be absent.
  if ! bind_compose_selection || ! pre_update_running_services="$(compose_running_services)"; then
    echo "ERR: could not discover running Compose services before update" >&2
    JOB_FINISHED_AT="$(now_iso)"
    export JOB_FINISHED_AT
    write_job_state "failed" "2"
    prune_job_logs || true
    exit 2
  fi
  pre_update_running_services_json="$(printf '%s\n' "${pre_update_running_services}" \
    | jq -Rsc 'split("\n") | map(select(length > 0)) | unique')"

  # The target-ref runner retains the exact preceding optional definitions.
  # The CLI repeats this idempotently under the same project lock.
  if ! python3 /usr/local/lib/optional_capture.py --root "${PROJECT_ROOT}" \
    --compose-args-json "${compose_selection}"; then
    JOB_FINISHED_AT="$(now_iso)"
    export JOB_FINISHED_AT
    write_job_state "failed" "2"
    prune_job_logs || true
    exit 2
  fi

  # Capture a plan snapshot for history/summary (best-effort).
  plan_json=""
  if [ -x "${BUILTIN_AGENT}" ]; then
    plan_json="$("${BUILTIN_AGENT}" update --self-update=false --plan --plan-json --remote="${REMOTE}" --ref="${REF}" --checkout="${CHECKOUT}" --include-ui="${INCLUDE_UI}" --local-changes="${LOCAL_CHANGES}" 2>/dev/null || true)"
  else
    plan_json="$("${AGENT_BIN}" update --self-update=false --plan --plan-json --remote="${REMOTE}" --ref="${REF}" --checkout="${CHECKOUT}" --include-ui="${INCLUDE_UI}" --local-changes="${LOCAL_CHANGES}" 2>/dev/null || true)"
  fi

  # Merge metadata into job state so the UI can show an actionable summary even if logs are pruned.
  meta_patch="$(jq -n \
    --arg pre_update_compose_sha256 "$(compose_selection_sha)" \
    --arg type "update" \
    --arg ref "${REF}" \
    --arg remote "${REMOTE}" \
    --arg repo_root "${PROJECT_ROOT}" \
    --arg checkout "${CHECKOUT}" \
    --arg local_changes "${LOCAL_CHANGES}" \
    --arg backup_dir_rel "${BACKUP_DIR_REL}" \
    --arg pre_update_branch "${pre_update_branch}" \
    --arg pre_update_sha "${pre_sha}" \
    --arg pre_update_ref "${pre_branch}" \
    --argjson pre_update_running_services "${pre_update_running_services_json}" \
    --arg plan_raw "${plan_json}" \
    '{
      type: $type,
      repo_root: $repo_root,
      ref: $ref,
      remote: $remote,
      checkout: ($checkout == "true"),
      local_changes: $local_changes,
      backup_dir_rel: $backup_dir_rel,
      pre_update_branch: $pre_update_branch,
      pre_update_compose_sha256: $pre_update_compose_sha256,
      pre_update_sha: (if ($pre_update_sha|length) == 0 then null else $pre_update_sha end),
      pre_update_ref: (if ($pre_update_ref|length) == 0 then null else $pre_update_ref end),
      pre_update_running_services: $pre_update_running_services,
      plan: (try ($plan_raw | fromjson) catch null)
    }')"

  state_file="${JOBS_DIR}/${JOB_ID}.json"
  if [ -f "${state_file}" ]; then
    jq -s '.[0] * .[1]' "${state_file}" <(echo "${meta_patch}") > "${state_file}.tmp" && mv "${state_file}.tmp" "${state_file}"
  else
    echo "${meta_patch}" > "${state_file}"
  fi

  # Only bounded fingerprints, immutable IDs and health words cross this boundary.
  local before_build
  before_build="$(read_update_runtime_snapshot before)" || before_build='{}'

  write_job_state "running" ""

  install_agent_if_needed

  set +e
  if [ -x "${BUILTIN_AGENT}" ]; then
    "${BUILTIN_AGENT}" update -v --self-update=false --remote="${REMOTE}" --ref="${REF}" --checkout="${CHECKOUT}" --backup-id="${JOB_ID}" --include-ui="${INCLUDE_UI}" --local-changes="${LOCAL_CHANGES}" 2>&1 | tee "${JOB_LOG_PATH}"
  else
    "${AGENT_BIN}" update -v --self-update=false --remote="${REMOTE}" --ref="${REF}" --checkout="${CHECKOUT}" --backup-id="${JOB_ID}" --include-ui="${INCLUDE_UI}" --local-changes="${LOCAL_CHANGES}" 2>&1 | tee "${JOB_LOG_PATH}"
  fi
  code="${PIPESTATUS[0]}"
  set -e

  JOB_FINISHED_AT="$(now_iso)"
  export JOB_FINISHED_AT

  if [ "${code}" -eq 0 ]; then
    # Keep logs on success so operators can review full output after the fact.
    sync_agent_cli || true
    write_job_state "success" "${code}"
  else
    failure_status="failed"
    failure_stage="update"
    failure_reason="update command failed"
    # Earlier warnings can be recovered. The CLI prints the terminal error last.
    local terminal_error
    terminal_error="$(tail -c 8192 "${JOB_LOG_PATH}" | awk 'NF { last=$0 } END { print last }')"
    local build_failure=null runtime_failure=null
    if [[ "${terminal_error}" == "Update resource check refused before checkout: "* ]]; then
      failure_stage="resource_preflight"
      failure_reason="${terminal_error#Update resource check refused before checkout: }"
      failure_reason="${failure_reason:0:2000}"
    elif grep -q "Check: FAIL" "${JOB_LOG_PATH}" 2>/dev/null; then
      failure_status="validation_failed"
      failure_stage="post_update_check"
      failure_reason="post-update agent check failed"
    elif grep -qi "cannot fast-forward" "${JOB_LOG_PATH}" 2>/dev/null; then
      failure_stage="diverged_branch"
      failure_reason="local branch diverged from target"
    elif [[ "${terminal_error}" == "stash pop failed and automatic recovery failed;"* ]]; then
      failure_stage="stash_conflict"
      failure_reason="local changes require manual stash conflict resolution"
    elif grep -qi "local-change policy\\|local changes.*--local-changes\\|re-run with --local-changes" "${JOB_LOG_PATH}" 2>/dev/null; then
      failure_stage="local_changes_decision_required"
      failure_reason="update stopped because local code changes need an explicit retain, overwrite, or abort decision"
    elif grep -qi "failed to parse.*ai-agent.*yaml\\|parse existing config/ai-agent.local.yaml" "${JOB_LOG_PATH}" 2>/dev/null; then
      failure_stage="config_parse_error"
      failure_reason="configuration YAML could not be parsed during migration"
    elif [[ "${terminal_error}" == "docker compose up --build failed:"* ||
            "${terminal_error}" == "docker compose build failed:"* ||
            "${terminal_error}" == "compose build failed; pending Docker actions retained for retry:"* ]]; then
      failure_stage="docker_failure"
      build_failure="$(jq -cn --argjson before "${before_build}" --argjson plan "${plan_json:-null}" \
        '[$before, ($plan.new_sha // null)]' | read_update_runtime_snapshot after)" || build_failure=null
      failure_reason="An image build failed. Open the update log for the build error."
      if grep -Eqi 'fatal error: Killed signal terminated program (cc1|cc1plus)' "${JOB_LOG_PATH}"; then
        failure_reason="An image build failed because the compiler was killed. Check available memory and swap before retrying."
      fi
    elif grep -qi "docker compose .*failed\\|failed to restart" "${JOB_LOG_PATH}" 2>/dev/null; then
      failure_stage="docker_failure"
      failure_reason="docker compose operation failed"
    fi
    # Capture a separate post-start outcome. A compose error alone never proves
    # that a new runtime started, and cannot grant failed-build Retry authority.
    if [ "${failure_stage}" = "post_update_check" ] || { [ "${failure_stage}" = "docker_failure" ] && [ "${build_failure}" = null ]; }; then
      runtime_failure="$(jq -cn --argjson before "${before_build}" --argjson plan "${plan_json:-null}" \
        '[$before, ($plan.new_sha // null)]' | read_update_runtime_snapshot post-start)" || runtime_failure=null
      if [ "$(jq -r '.state // "uncertain"' <<<"${runtime_failure:-null}")" = "started_unhealthy" ]; then
        failure_stage="started_unhealthy"
        failure_reason="New containers and images were observed, but a service was unhealthy. This is not a failed-build Retry."
      else
        failure_stage="runtime_uncertain"
        failure_reason="AVA could not verify whether the replacement services started successfully. Inspect the update log and host before choosing recovery."
      fi
    fi
    failure_patch="$(jq -n \
      --argjson build_failure "${build_failure:-null}" \
      --argjson runtime_failure "${runtime_failure:-null}" \
      --arg failed_stage "${failure_stage}" \
      --arg failure_reason "${failure_reason}" \
      '{failed_stage: $failed_stage, failure_reason: $failure_reason} + (if $build_failure == null then {} else {build_failure: $build_failure} end) + (if $runtime_failure == null then {} else {runtime_failure: $runtime_failure} end)')"
    jq -s '.[0] * .[1]' "${JOBS_DIR}/${JOB_ID}.json" <(echo "${failure_patch}") > "${JOBS_DIR}/${JOB_ID}.json.tmp" \
      && mv "${JOBS_DIR}/${JOB_ID}.json.tmp" "${JOBS_DIR}/${JOB_ID}.json" 2>/dev/null || true
    write_job_state "${failure_status}" "${code}"
  fi

  prune_job_logs || true
  exit "${code}"
}

run_rollback() {
  if [ -z "${JOB_ID}" ]; then
    echo "ERR: AAVA_UPDATE_JOB_ID is required for rollback mode" >&2
    exit 2
  fi
  if [ -z "${ROLLBACK_FROM_JOB}" ]; then
    echo "ERR: AAVA_UPDATE_ROLLBACK_FROM_JOB is required for rollback mode" >&2
    exit 2
  fi

  acquire_job_control || exit 2

  JOB_STARTED_AT="$(now_iso)"
  export JOB_STARTED_AT

  JOB_LOG_PATH="${JOBS_DIR}/${JOB_ID}.log"
  export JOB_LOG_PATH

  if ! acquire_update_lock 2> >(tee -a "${JOB_LOG_PATH}" >&2); then
    JOB_FINISHED_AT="$(now_iso)"
    export JOB_FINISHED_AT
    write_job_state "failed" "2"
    prune_job_logs || true
    exit 2
  fi

  src_state="${JOBS_DIR}/${ROLLBACK_FROM_JOB}.json"
  if [ ! -f "${src_state}" ]; then
    echo "ERR: source job not found: ${ROLLBACK_FROM_JOB}" >&2
    write_job_state "failed" "2"
    exit 2
  fi

  pre_sha="$(jq -r '.pre_update_sha // empty' "${src_state}" 2>/dev/null || true)"
  pre_branch="$(jq -r '.pre_update_branch // empty' "${src_state}" 2>/dev/null || true)"
  backup_rel="$(jq -r '.backup_dir_rel // empty' "${src_state}" 2>/dev/null || true)"
  src_include_ui="$(jq -r '.include_ui // empty' "${src_state}" 2>/dev/null || true)"
  has_pre_update_running_services=false
  pre_update_running_services_json='[]'
  if jq -e '.pre_update_running_services | type == "array"' "${src_state}" >/dev/null 2>&1; then
    has_pre_update_running_services=true
    pre_update_running_services_json="$(jq -c '.pre_update_running_services | map(tostring) | unique' "${src_state}")"
  fi

  if [ -z "${pre_branch}" ] || [ -z "${backup_rel}" ]; then
    echo "ERR: source job missing rollback metadata (pre_update_branch/backup_dir_rel)" >&2
    write_job_state "failed" "2"
    exit 2
  fi

  if ! verify_rollback_source "${pre_branch}" "${pre_sha}"; then
    write_job_state "failed" "2"
    exit 2
  fi

  include_ui_effective="${src_include_ui}"
  if [ "${include_ui_effective}" != "true" ] && [ "${include_ui_effective}" != "false" ]; then
    include_ui_effective="${INCLUDE_UI}"
  fi

  rollback_default_rebuild=("ai_engine")
  if ! bind_compose_selection || ! rollback_existing_services="$(compose_existing_services)"; then
    echo "ERR: could not discover existing Compose services before rollback" >&2
    write_job_state "failed" "2"
    prune_job_logs || true
    exit 2
  fi
  # Older jobs predate the selector fingerprint. For those jobs the live
  # label proof and active-call gate still apply before checkout and recreate.
  if ! jq -e --arg selection "$(compose_selection_sha)" '
      (has("pre_update_compose_sha256") | not) or .pre_update_compose_sha256 == $selection' "${src_state}" >/dev/null; then
    echo "ERR: the current Compose selection differs from the source job; inspect the installation before rollback" >&2
    write_job_state "failed" "2"
    exit 2
  fi
  if grep -Fxq "local_ai_server" <<<"${rollback_existing_services}" \
    || jq -e 'index("local_ai_server") != null' <<<"${pre_update_running_services_json}" >/dev/null; then
    rollback_default_rebuild+=("local_ai_server")
  fi
  if [ "${include_ui_effective}" = "true" ]; then
    rollback_default_rebuild+=("admin_ui")
  fi
  rollback_default_rebuild_json="$(printf '%s\n' "${rollback_default_rebuild[@]}" | jq -Rsc 'split("\n") | map(select(length > 0))')"

  # Prefer the original job plan to determine which services were impacted.
  plan_patch="$(jq -c --arg include_ui "${include_ui_effective}" --argjson fallback_rebuild "${rollback_default_rebuild_json}" '
    def arr(x): (x // []) | map(select(. != null)) | map(tostring);
    def filter_ui(a): if $include_ui == "true" then a else a | map(select(. != "admin_ui")) end;
    def r: filter_ui(arr(.plan.services_rebuild));
    def s: filter_ui(arr(.plan.services_restart));
    def missing: ((r|length) == 0 and (s|length) == 0);
    {
      services_rebuild: (if missing then $fallback_rebuild else r end),
      services_restart: (if missing then [] else s end),
      changed_file_count: (.plan.changed_file_count // null),
      compose_changed: (.plan.compose_changed // false)
    }' "${src_state}" 2>/dev/null || jq -cn --argjson fallback_rebuild "${rollback_default_rebuild_json}" '{services_rebuild:$fallback_rebuild,services_restart:[],changed_file_count:null,compose_changed:false}')"

  # Exact rollback set, before source/config restoration or job-state changes.
  local rollback_preflight
  if ! rollback_preflight="$("${BUILTIN_AGENT}" update-preflight --services "$(jq -r '.services_rebuild | join(",")' <<<"${plan_patch}")" 2>&1)"; then
    printf '%s\n' "${rollback_preflight}" >&2
    record_preflight_refusal "${rollback_preflight}"
    exit 2
  fi

  meta_patch="$(jq -n \
    --arg type "rollback" \
    --arg from_job_id "${ROLLBACK_FROM_JOB}" \
    --arg ref "${pre_branch}" \
    --arg backup_dir_rel "${backup_rel}" \
    --arg pre_update_branch "${pre_branch}" \
    --arg pre_update_sha "${pre_sha}" \
    --arg include_ui "${include_ui_effective}" \
    --argjson pre_update_running_services "${pre_update_running_services_json}" \
    --argjson plan "${plan_patch}" \
    '{
      type: $type,
      rollback_from_job_id: $from_job_id,
      ref: $ref,
      backup_dir_rel: $backup_dir_rel,
      pre_update_branch: $pre_update_branch,
      pre_update_sha: $pre_update_sha,
      include_ui: ($include_ui == "true"),
      pre_update_running_services: $pre_update_running_services,
      plan: $plan
    }')"

  state_file="${JOBS_DIR}/${JOB_ID}.json"
  if [ -f "${state_file}" ]; then
    jq -s '.[0] * .[1]' "${state_file}" <(echo "${meta_patch}") > "${state_file}.tmp" && mv "${state_file}.tmp" "${state_file}"
  else
    echo "${meta_patch}" > "${state_file}"
  fi

  write_job_state "running" ""

  set +e
  (
    set -euo pipefail

    echo "==> Rollback requested" >&2
    echo "==> Source job: ${ROLLBACK_FROM_JOB}" >&2
    echo "==> Restoring code to: ${pre_branch}" >&2
    echo "==> Restoring operator config from: ${backup_rel}" >&2

    mapfile -t rebuild_services < <(jq -r '.services_rebuild[]?' <<<"${plan_patch}" 2>/dev/null || true)
    mapfile -t restart_services < <(jq -r '.services_restart[]?' <<<"${plan_patch}" 2>/dev/null || true)
    compose_changed="$(jq -r '.compose_changed // false' <<<"${plan_patch}" 2>/dev/null || echo false)"

    recovery_running_svcs=()
    if [ "${has_pre_update_running_services}" = "true" ]; then
      mapfile -t recovery_running_svcs < <(jq -r '.[]' <<<"${pre_update_running_services_json}")
    else
      # Compatibility for jobs created before the snapshot field existed.
      if ! running_services_snapshot="$(compose_running_services)"; then
        echo "ERR: could not discover running Compose services during rollback" >&2
        exit 1
      fi
      if [ -n "${running_services_snapshot}" ]; then
        mapfile -t recovery_running_svcs <<<"${running_services_snapshot}"
      fi
    fi
    if [ "${include_ui_effective}" != "true" ]; then
      mapfile -t recovery_running_svcs < <(printf '%s\n' "${recovery_running_svcs[@]}" \
        | awk 'NF && $0 != "ava_bot" && $0 != "ava_agent" && $0 != "admin_ui" && !seen[$0]++')
    else
      mapfile -t recovery_running_svcs < <(printf '%s\n' "${recovery_running_svcs[@]}" \
        | awk 'NF && !seen[$0]++')
    fi

    if [ "${#rebuild_services[@]}" -eq 0 ] && [ "${#restart_services[@]}" -eq 0 ]; then
      echo "==> No service impact found in source plan; defaulting rollback targets to ${rollback_default_rebuild[*]}" >&2
      rebuild_services=("${rollback_default_rebuild[@]}")
    fi

    rollback_touches_calls=false
    rollback_changes_local_ai=false
    if [ "${compose_changed}" = "true" ]; then
      rollback_touches_calls=true
      # Older job plans may omit Local AI even though Compose reconciliation
      # recreates every previously running service. Guard the actual targets.
      for running in "${recovery_running_svcs[@]}"; do
        if [ "${running}" = "local_ai_server" ]; then
          rollback_changes_local_ai=true
          break
        fi
      done
    fi
    for svc in "${rebuild_services[@]}" "${restart_services[@]}"; do
      if [ "${svc}" = "ai_engine" ]; then
        rollback_touches_calls=true
      fi
      if [ "${svc}" = "local_ai_server" ]; then
        for running in "${recovery_running_svcs[@]}"; do
          if [ "${running}" = "local_ai_server" ]; then
            rollback_touches_calls=true
            rollback_changes_local_ai=true
          fi
        done
      fi
    done
    if [ "${rollback_touches_calls}" = "true" ]; then
      guard_rollback_active_calls "${rollback_changes_local_ai}"
    fi

    verify_rollback_source "${pre_branch}" "${pre_sha}"

    # Best-effort: preserve any current local changes before switching branches.
    if [ -n "$(git -c safe.directory="${PROJECT_ROOT}" status --porcelain --untracked-files=no 2>/dev/null || true)" ]; then
      echo "==> Working tree is dirty; stashing changes (best-effort)" >&2
      git -c safe.directory="${PROJECT_ROOT}" stash push -m "aava rollback ${JOB_ID}" >/dev/null 2>&1 || true
    fi

    checkout_error="$(mktemp)"
    if ! git -c safe.directory="${PROJECT_ROOT}" checkout "${pre_branch}" 2>"${checkout_error}"; then
      if grep -qi "untracked working tree files would be overwritten" "${checkout_error}"; then
        echo "==> Untracked paths conflict with rollback target; preserving them in a dedicated stash" >&2
        git -c safe.directory="${PROJECT_ROOT}" stash push -u \
          -m "aava rollback ${JOB_ID} untracked checkout conflicts" >/dev/null
        git -c safe.directory="${PROJECT_ROOT}" checkout "${pre_branch}"
      else
        cat "${checkout_error}" >&2
        rm -f "${checkout_error}"
        exit 1
      fi
    fi
    rm -f "${checkout_error}"

    verify_rollback_source "${pre_branch}" "${pre_sha}" true

    if [ -f "${PROJECT_ROOT}/${backup_rel}/.env" ]; then
      cp -f "${PROJECT_ROOT}/${backup_rel}/.env" "${PROJECT_ROOT}/.env"
    fi
    if [ -f "${PROJECT_ROOT}/${backup_rel}/config/ai-agent.yaml" ]; then
      mkdir -p "${PROJECT_ROOT}/config"
      cp -f "${PROJECT_ROOT}/${backup_rel}/config/ai-agent.yaml" "${PROJECT_ROOT}/config/ai-agent.yaml"
    fi
    if [ -f "${PROJECT_ROOT}/${backup_rel}/config/ai-agent.local.yaml" ]; then
      mkdir -p "${PROJECT_ROOT}/config"
      cp -f "${PROJECT_ROOT}/${backup_rel}/config/ai-agent.local.yaml" "${PROJECT_ROOT}/config/ai-agent.local.yaml"
    fi
    if [ -f "${PROJECT_ROOT}/${backup_rel}/config/users.json" ]; then
      mkdir -p "${PROJECT_ROOT}/config"
      cp -f "${PROJECT_ROOT}/${backup_rel}/config/users.json" "${PROJECT_ROOT}/config/users.json"
    fi
    if [ -d "${PROJECT_ROOT}/${backup_rel}/config/contexts" ]; then
      mkdir -p "${PROJECT_ROOT}/config"
      tmp_contexts="${PROJECT_ROOT}/config/contexts.rollback-tmp"
      rm -rf "${tmp_contexts}"
      cp -r "${PROJECT_ROOT}/${backup_rel}/config/contexts" "${tmp_contexts}"
      rm -rf "${PROJECT_ROOT}/config/contexts"
      mv "${tmp_contexts}" "${PROJECT_ROOT}/config/contexts"
    fi

    if [ "${compose_changed}" = "true" ]; then
      # Reconcile the services that were running before the update. A partial
      # failure may have stopped or removed one, so current state is not
      # authoritative here.
      targets=("${recovery_running_svcs[@]}")
      for svc in "${rebuild_services[@]}" "${restart_services[@]}"; do
        [[ -z "${svc}" ]] && continue
        for r in "${recovery_running_svcs[@]}"; do
          if [ "${svc}" = "${r}" ]; then
            targets+=("${svc}")
            break
          fi
        done
      done
      if [ "${include_ui_effective}" != "true" ]; then
        mapfile -t targets < <(printf '%s\n' "${targets[@]}" | awk 'NF && $0 != "ava_bot" && $0 != "ava_agent" && $0 != "admin_ui" && !seen[$0]++')
      else
        mapfile -t targets < <(printf '%s\n' "${targets[@]}" | awk 'NF && $0 != "ava_bot" && $0 != "ava_agent" && !seen[$0]++')
      fi
      echo "==> Compose changed; will reconcile after image builds: ${targets[*]:-none}" >&2
      echo "==> ${OPTIONAL_SERVICES_RULE}" >&2
    fi

    # Preserve pre-update runtime state: running services may be recreated, while any
    # existing-but-stopped rebuild target gets an image-only rebuild. Never use
    # compose up for a service that was stopped before the update.
    if ! existing_services_snapshot="$(compose_existing_services)"; then
      echo "ERR: could not discover existing Compose services during rollback" >&2
      exit 1
    fi
    existing_svcs_now=()
    if [ -n "${existing_services_snapshot}" ]; then
      mapfile -t existing_svcs_now <<<"${existing_services_snapshot}"
    fi
    filtered_rebuild_services=()
    build_only_services=()
    for svc in "${rebuild_services[@]}"; do
      eligible=false
      for r in "${recovery_running_svcs[@]}"; do
        if [ "${svc}" = "${r}" ]; then
          eligible=true
          break
        fi
      done
      if [ "${eligible}" = "true" ]; then
        filtered_rebuild_services+=("${svc}")
        continue
      fi
      for existing in "${existing_svcs_now[@]}"; do
        if [ "${svc}" = "${existing}" ]; then
          build_only_services+=("${svc}")
          break
        fi
      done
    done
    rebuild_services=("${filtered_rebuild_services[@]}")

    mapfile -t restart_services < <(
      for svc in "${restart_services[@]}"; do
        for r in "${recovery_running_svcs[@]}"; do
          if [ "${svc}" = "${r}" ]; then
            printf '%s\n' "${svc}"
            break
          fi
        done
      done
    )

    if [ "${#build_only_services[@]}" -gt 0 ]; then
      echo "==> Rebuilding stopped service images without starting them: ${build_only_services[*]}" >&2
      bound_compose_build "${build_only_services[@]}"
    fi

    if [ "${#rebuild_services[@]}" -gt 0 ]; then
      echo "==> Rebuilding services: ${rebuild_services[*]}" >&2
      bound_compose_build "${rebuild_services[@]}"
    fi

    # A long build can outlast the initial active-call check. Check again
    # immediately before any runtime reconciliation or recreation.
    if [ "${rollback_touches_calls}" = "true" ]; then
      guard_rollback_active_calls "${rollback_changes_local_ai}"
    fi
    verify_rollback_source "${pre_branch}" "${pre_sha}" true
    if [ "${compose_changed}" = "true" ] && [ "${#targets[@]}" -gt 0 ]; then
      bound_compose up -d --no-build --pull never "${targets[@]}"
    fi
    if [ "${#rebuild_services[@]}" -gt 0 ]; then
      bound_compose up -d --no-build --pull never "${rebuild_services[@]}"
    fi

    if [ "${#restart_services[@]}" -gt 0 ]; then
      echo "==> Restarting services: ${restart_services[*]}" >&2
      for svc in "${restart_services[@]}"; do
        bound_compose restart "${svc}" || bound_compose up -d --no-build --pull never "${svc}"
      done
    fi

    verify_rollback_source "${pre_branch}" "${pre_sha}" true

    # Successful rollback supersedes forward-update intent. Archive rather
    # than replaying (or deleting) that journal after the old code is restored.
    if [ -e "${UPDATES_DIR}/pending-docker.json" ] || [ -L "${UPDATES_DIR}/pending-docker.json" ]; then
      mkdir -p "${UPDATES_DIR}/rolled-back"
      mv -- "${UPDATES_DIR}/pending-docker.json" "${UPDATES_DIR}/rolled-back/${JOB_ID}.pending-docker.json"
    fi
  ) 2>&1 | tee "${JOB_LOG_PATH}"
  code="${PIPESTATUS[0]}"
  set -e

  JOB_FINISHED_AT="$(now_iso)"
  export JOB_FINISHED_AT

  if [ "${code}" -eq 0 ]; then
    # Keep logs on success so operators can review full output after the fact.
    sync_agent_cli || true
    if ! verify_rollback_source "${pre_branch}" "${pre_sha}" true; then
      code=2
    fi
  fi
  if [ "${code}" -eq 0 ]; then
    # Final, non-blocking: refresh installed optional services; never fails the rollback.
    echo "==> ${OPTIONAL_SERVICES_RULE}" >>"${JOB_LOG_PATH}"
    (cd "${PROJECT_ROOT}" && bash scripts/optional-refresh.sh) >>"${JOB_LOG_PATH}" 2>&1 || true
    write_job_state "success" "${code}"
  else
    write_job_state "failed" "${code}"
  fi

  prune_job_logs || true
  exit "${code}"
}

record_preflight_refusal() {
  local preflight_output="$1" preflight_state preflight_tmp
  # Capacity can change after Web admission. Keep an already reserved job
  # terminal without creating a job, checkout, build, or spool directory.
  if [[ "${JOB_ID}" =~ ^[0-9a-f]{32}$ ]]; then
    preflight_state="${JOBS_DIR}/${JOB_ID}.json"
    if [ -f "${preflight_state}" ] && [ ! -L "${preflight_state}" ]; then
      preflight_tmp="$(mktemp "${JOBS_DIR}/.preflight-${JOB_ID}.XXXXXX")" || preflight_tmp=""
      if [ -n "${preflight_tmp}" ]; then
        if jq --arg reason "${preflight_output:0:4000}" --arg ended "$(now_iso)" \
          '. + {status:"failed",exit_code:2,failed_stage:"resource_preflight",failure_reason:$reason,finished_at:$ended}' \
          "${preflight_state}" > "${preflight_tmp}"; then
          # Match normal runner marker readability across the two writers;
          # only this newly created temporary file changes mode.
          chmod 0644 "${preflight_tmp}"
          mv "${preflight_tmp}" "${preflight_state}"
        else
          rm -f -- "${preflight_tmp}"
        fi
      fi
    fi
  fi
}

main() {
  cd "${PROJECT_ROOT}"
  if [ "${MODE}" != "plan" ]; then
    local preflight_args=()
    # Only the forward runner defers unavailable external proof until the CLI resolves the target.
    # Rollback remains strict, and normal update always performs final preflight before mutation.
    if [ "${MODE}" = "run" ]; then preflight_args+=(--internal-preliminary); fi
    local preflight_output preflight_code
    if preflight_output="$("${BUILTIN_AGENT}" update-preflight "${preflight_args[@]}" 2>&1)"; then
      :
    else
      preflight_code=$?
      printf '%s\n' "${preflight_output}" >&2
      if [ -f "${JOBS_DIR}/${JOB_ID}.json" ]; then
        acquire_job_control || exit 2
        record_preflight_refusal "${preflight_output}"
      fi
      exit "${preflight_code}"
    fi
  fi
  ensure_dirs

  case "${MODE}" in
    plan) run_plan ;;
    run) run_update ;;
    rollback) run_rollback ;;
    *)
      echo "ERR: unknown mode: ${MODE} (expected run|plan|rollback)" >&2
      exit 2
      ;;
  esac
}

main "$@"

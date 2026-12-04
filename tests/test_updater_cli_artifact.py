"""Source CLI sync uses the reviewed build/export target without changing source files."""
import os
from pathlib import Path
import subprocess

import pytest

ROOT=Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('outcome',['success','failure','legacy'])
def test_source_cli_export_uses_identity_stage_and_cleans_output(tmp_path,outcome):
    project=tmp_path/'project';(project/'scripts').mkdir(parents=True);(project/'updater').mkdir()
    (project/'scripts/build_prepare8_identity.py').write_text('print("7.7.6")\n')
    (project/'updater/Dockerfile').write_text('FROM scratch AS cli-artifact\n' if outcome!='legacy' else 'FROM debian:bookworm-slim\n')
    original=project/'cli-source';original.write_text('unchanged source')
    bundled=tmp_path/'bundled';bundled.write_text('bundled CLI');bundled.chmod(0o755)
    helper=tmp_path/'build-helper';log=tmp_path/'build.log';destination=tmp_path/'destination'
    helper.write_text('''#!/bin/bash
set -eu
printf '%s\\n' "$@" > "$BUILD_LOG"
for arg in "$@"; do
 case "$arg" in type=local,dest=*) target="${arg#type=local,dest=}";; esac
done
printf '%s' "$target" > "$BUILD_DESTINATION"
[ "$FAIL_EXPORT" != true ] || exit 2
printf 'exported CLI' > "$target/agent"
''');helper.chmod(0o755)
    source=(ROOT/'updater/run.sh').read_text();start=source.index('sync_agent_cli() {\n');end=source.index('\n}\n\nwrite_job_state() {',start)+3
    script='''set -euo pipefail
git() { case "$*" in *describe*) printf 'v7.7.5-3-gfixture\\n';; *) printf 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\\n';; esac; }
docker() { if [ "$1" = version ]; then printf 'linux/amd64\\n'; else printf 'legacy Docker build\\n' > "$BUILD_LOG"; fi; return 0; }
'''+source[start:end]+'\nsync_agent_cli\n'
    env=dict(os.environ,PROJECT_ROOT=str(project),BIN_DIR=str(project/'.agent/bin'),AGENT_BIN=str(project/'.agent/bin/agent'),
             BUILTIN_AGENT=str(bundled),BUILD_CLI_FROM_SOURCE='true',UPDATE_CLI_HOST='false',CLI_INSTALL_PATH='',
             COMPOSE_BUILD_HELPER=str(helper),BUILD_LOG=str(log),BUILD_DESTINATION=str(destination),FAIL_EXPORT=str(outcome=='failure').lower())
    result=subprocess.run(['bash','-c',script],env=env,capture_output=True,text=True,timeout=10)
    assert result.returncode==0,result.stderr
    assert original.read_text()=='unchanged source'
    commands=log.read_text()
    if outcome=='legacy':
        assert 'legacy Docker build' in commands
        assert not destination.exists()
    else:
        assert '--target\ncli-artifact\n' in commands
        assert '--platform\nlinux/amd64\n' in commands
        assert 'AAVA_CLI_VERSION=7.7.6' in commands and 'AAVA_SOURCE_SHA='+'a'*40 in commands
        assert '--output\ntype=local,dest=' in commands
        assert not Path(destination.read_text()).exists()
    if outcome=='failure':assert 'Verify Docker 23+ and local output support' in result.stderr
    expected='exported CLI' if outcome=='success' else 'bundled CLI'
    assert (project/'.agent/bin/agent').read_text()==expected


@pytest.mark.parametrize('failure',[False,True])
def test_rendered_recovery_cli_artifact_commands_cleanup_temporary_context(tmp_path,failure):
    from api import system
    detail=system._update_plan_failure_detail(host_root='/opt/example',ref='main',include_ui=True,checkout=True,updater_output='synthetic permission failure')
    start=detail.index('AAVA_CLI_REF=main\n')
    boundary='trap - EXIT HUP INT TERM\n'
    bootstrap=detail[start:detail.index(boundary,start)+len(boundary)]
    helper=tmp_path/'builder';log=tmp_path/'build.log';installed=tmp_path/'installed-agent';temporary=tmp_path/'temporary';temporary.mkdir()
    helper.write_text('''#!/bin/bash
set -eu
printf '%s\\n' "$@" > "$BUILD_LOG"
for arg in "$@"; do case "$arg" in type=local,dest=*) target="${arg#type=local,dest=}";; esac; done
[ "$FAIL_EXPORT" != true ] || exit 2
printf 'exported recovery CLI' > "$target/agent"
''');helper.chmod(0o755)
    harness='''set -euo pipefail
aava_git() { printf 'https://example.invalid/source.git\\n'; }
git() {
 if [ "$1" = clone ]; then
  for last in "$@"; do :; done
  mkdir -p "$last/scripts" "$last/updater" "$last/cli/internal/buildpolicy"
  printf 'print("7.7.6")\\n' > "$last/scripts/build_prepare8_identity.py"
  printf 'FROM scratch AS cli-artifact\\n' > "$last/updater/Dockerfile"
  cp "$TEST_BUILDER" "$last/cli/internal/buildpolicy/compose-build.sh"
 else
  printf 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\\n'
 fi
}
sudo() {
 if [ "$1" = install ]; then
  shift; [ "$1" = -m ]; shift 2
  cp "$1" "$TEST_INSTALLED"
 elif [ "$1" = docker ]; then
  printf 'linux/amd64\\n'
 elif [ "$1" = bash ]; then
  shift; bash "$@"
 elif [ "$1" = rm ]; then
  shift; command rm "$@"
 else
  return 99
 fi
}
'''+bootstrap
    result=subprocess.run(['bash','-c',harness],capture_output=True,text=True,timeout=10,env=dict(os.environ,
        TMPDIR=str(temporary),TEST_BUILDER=str(helper),BUILD_LOG=str(log),TEST_INSTALLED=str(installed),FAIL_EXPORT=str(failure).lower()))
    assert result.returncode==(2 if failure else 0),result.stderr
    commands=log.read_text()
    assert '--target\ncli-artifact\n' in commands
    assert '--platform\nlinux/amd64\n' in commands
    assert 'AAVA_SOURCE_SHA='+'a'*40 in commands and 'AAVA_CLI_VERSION=7.7.6' in commands
    assert list(temporary.iterdir())==[]
    if failure:assert not installed.exists()
    else:assert installed.read_text()=='exported recovery CLI'

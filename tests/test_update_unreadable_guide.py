"""Host guidance stays read-only and guards unresolved operator placeholders."""
import fcntl
from pathlib import Path
import subprocess


GUIDE = Path(__file__).resolve().parents[1] / 'docs/UPGRADE_7_7_6.md'


def block():
    text=GUIDE.read_text()
    section=text.split('### Unreadable update record',1)[1].split('### Supported verified restore',1)[0]
    return section.split('```bash\n',1)[1].split('\n```',1)[0]


def test_unreadable_host_template_stops_before_commands_until_job_and_path_are_set():
    result=subprocess.run(['bash','-c','docker() { echo UNEXPECTED; }; stat() { echo UNEXPECTED; };\n'+block()],capture_output=True,text=True)
    assert result.returncode==2 and 'UNEXPECTED' not in result.stdout


def test_host_metadata_checks_preserve_job_bytes_and_held_lease(tmp_path):
    job='a'*32;directory=tmp_path/'.agent/updates';(directory/'jobs').mkdir(parents=True)
    saved=directory/'jobs'/(job+'.json');saved.write_bytes(b'{synthetic-private-sentinel')
    lease=directory/'control.lock';lease.write_bytes(b'unchanged lease')
    before=saved.stat();source=block().replace('REPLACE_WITH_THE_32_HEX_JOB_ID',job).replace('/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH',str(tmp_path))
    fake='''docker() {
  case "$*" in
    'context show') printf synthetic-context ;;
    'ps -aq '*) printf '%064d\\n' 1 ;;
    'ps -a '*) printf 'synthetic runner metadata\\n' ;;
    'inspect '*) printf 'id=fixture name=fixture state=exited running=false pid=0\\n' ;;
    *) return 91 ;;
  esac
}
stat() { printf 'synthetic file metadata\\n'; }
'''
    with lease.open('rb') as held:
        fcntl.flock(held,fcntl.LOCK_EX|fcntl.LOCK_NB)
        result=subprocess.run(['bash','-c',fake+source],capture_output=True,text=True)
        assert result.returncode==0,result.stderr
        with lease.open('rb') as other:
            try:
                fcntl.flock(other,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                raise AssertionError('host checks must not release an owned lease')
        assert lease.read_bytes()==b'unchanged lease'
    assert saved.read_bytes()==b'{synthetic-private-sentinel'
    assert (saved.stat().st_ino,saved.stat().st_mode,saved.stat().st_uid,saved.stat().st_gid)==(before.st_ino,before.st_mode,before.st_uid,before.st_gid)
    assert 'synthetic-private-sentinel' not in result.stdout


def test_host_projection_never_requests_environment_logs_or_repair_and_links_real_restore_steps():
    source=block();text=GUIDE.read_text()
    assert '.State.Pid' in source and '.State.Status' in source
    assert all(value not in source for value in ['.Config.Env','{{json .}}','docker logs','cat ', 'rm ', 'chown ', '--apply','update-recover.sh'])
    assert '[supported verified restore procedure](#supported-verified-restore)' in text
    assert '### Supported verified restore' in text
    assert 'scripts/ava-restore-7x.sh' in text and '--dry-run' in text and '--check-restored' in text

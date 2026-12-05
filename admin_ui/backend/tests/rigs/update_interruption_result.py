"""Root-private journal to existing readable job-result boundary, on native Linux.

Uses the actual shipped runner functions. No Docker/update/deployment is run.
"""
import json
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def function(source,name,following):
    start=source.index(name+'() {\n')
    return source[start:source.index('\n}\n\n'+following+'() {',start)+3]


def execute(root,script,env):
    result=subprocess.run(['bash','-c',script],env={**os.environ,**env},cwd=root,
        capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stderr[-4096:]


def qualify():
    if not sys.platform.startswith('linux') or os.geteuid()!=0:
        raise RuntimeError('This disposable root-boundary fixture requires native Linux root')
    packaged=Path('/usr/local/bin/aava-update-runner')
    runner=(packaged if packaged.is_file() else Path(__file__).resolve().parents[4]/'updater/run.sh').read_text()
    script=function(runner,'read_update_interruption_facts','write_job_state')+'\n'+function(runner,'write_job_state','run_plan')+'\nwrite_job_state failed 2\n'
    root=Path(tempfile.mkdtemp(prefix='ava-interruption-result-',dir='/tmp'))
    try:
        root.chmod(0o2775);os.chown(root,0,1000)
        def git(*args):
            return subprocess.check_output(['git','-C',str(root),*args],text=True).strip()
        git('init','-q');git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
        (root/'tracked').write_text('before\n');git('add','tracked');git('commit','-qm','Fixture before')
        before=git('rev-parse','HEAD')
        (root/'tracked').write_text('after\n');git('commit','-qam','Fixture after');after=git('rev-parse','HEAD')
        jobs=root/'.agent/updates/jobs';jobs.mkdir(parents=True)
        for directory in (root/'.agent',root/'.agent/updates',jobs):
            os.chown(directory,1000,1000);directory.chmod(0o2775)
        journal=root/'.agent/updates/pending-docker.json'
        journal.write_text(json.dumps(dict(version=1,base_sha=before,target_sha=after,actual_sha=after,
            rebuild=['ai_engine','admin_ui'],restart=[],finish_command='private command must not be published')))
        journal.chmod(0o600)
        def identity():
            info=journal.stat()
            return (info.st_ino,info.st_mode,info.st_uid,info.st_gid,info.st_mtime_ns,info.st_ctime_ns,journal.read_bytes())
        original=identity()
        env=dict(PROJECT_ROOT=str(root),JOBS_DIR=str(jobs),JOB_ID='f'*32,AAVA_UPDATE_RESOLVED_SHA=after,
            JOB_STARTED_AT='2026-01-01T00:00:00Z',JOB_FINISHED_AT='2026-01-01T00:01:00Z',INCLUDE_UI='true',JOB_LOG_PATH='')
        state=jobs/('f'*32+'.json')
        state.write_text(json.dumps(dict(job_id='f'*32,type='update',repo_root=str(root),ref='release/7.7',checkout=True,resolved_target_commit=after)))
        state.chmod(0o644)
        execute(root,script,env)
        # Existing writer's normal mode must allow Admin to consume its result.
        assert state.stat().st_mode&0o004
        def appuser():
            os.setgroups([1000]);os.setgid(1000);os.setuid(1000)
        consumer='''import json,sys,os
try:
    open(sys.argv[1],'rb')
except PermissionError:
    pass
else:
    raise AssertionError('Private journal unexpectedly readable')
value=json.load(open(sys.argv[2]))
facts=value['interrupted_update_facts']
assert set(facts)=={'schema_version','target_commit','source_before','source_after','pending_docker','journal_identity'}
assert facts['source_before']==sys.argv[3] and facts['source_after']==sys.argv[4]
assert facts['target_commit']==sys.argv[4]
assert value['resolved_target_commit']==sys.argv[4] and value['checkout'] is True
assert len(facts['journal_identity'])==9 and facts['journal_identity'][3]=='0'
assert all(type(v) is str for v in facts['journal_identity'])
st=os.lstat(sys.argv[1])
observed=[str(v) for v in (st.st_dev,st.st_ino,st.st_mode,st.st_uid,st.st_gid,st.st_nlink,st.st_size,st.st_mtime_ns,st.st_ctime_ns)]
assert facts['journal_identity']==observed, 'Actual jq runtime changed the source witness'
assert facts['pending_docker']=={'rebuild':['ai_engine','admin_ui'],'restart':[]}
assert 'private command' not in json.dumps(value)
print('shared_result_readable_private_journal_denied')
'''
        result=subprocess.run([sys.executable,'-c',consumer,str(journal),str(state),before,after],
            preexec_fn=appuser,capture_output=True,text=True,timeout=10)
        assert result.returncode==0,result.stderr
        assert original==identity(),'Publisher modified private journal'
        # SIGKILL bypasses the CLI's deferred actual_sha write. Fresh bound
        # HEAD still proves the known target; no guessing a moved source.
        value=json.loads(journal.read_text());value.pop('actual_sha');journal.write_text(json.dumps(value));journal.chmod(0o600)
        execute(root,script,env)
        assert json.loads(state.read_text())['interrupted_update_facts']['source_after']==after
        # A target/source mismatch or unsafe file must publish no positive facts.
        for bad in ('target','unexpected_head','symlink'):
            if bad=='target':
                execute(root,script,{**env,'AAVA_UPDATE_RESOLVED_SHA':'a'*40})
            elif bad=='unexpected_head':
                (root/'tracked').write_text('unrelated\n');git('commit','-qam','Unrelated fixture revision')
                execute(root,script,env)
                git('reset','--hard',after)
            else:
                saved=journal.with_name('saved');journal.rename(saved);journal.symlink_to(saved)
                execute(root,script,env)
            assert json.loads(state.read_text())['interrupted_update_facts'] is None
        print(json.dumps(dict(passed=True,private_journal_mode='0600',private_journal_reader='root',
            admin_reader_uid=1000,shared_result_readable=True,private_journal_denied=True,private_journal_unchanged=True,
            jq_version=subprocess.check_output(['jq','--version'],text=True).strip(),
            packaged_runner=packaged.is_file(),runner_sha256=hashlib.sha256(runner.encode()).hexdigest())))
    finally:shutil.rmtree(root)


if __name__=='__main__':qualify()

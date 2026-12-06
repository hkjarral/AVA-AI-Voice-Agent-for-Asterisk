//go:build !windows

package main

import (
	"encoding/json"
	"golang.org/x/sys/unix"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"github.com/hkjarral/ava-ai-voice-agent-for-asterisk/cli/internal/prepare8"
)

func TestConsumedWebRunnerAdoptsFD201WithoutHostNamespaces(t *testing.T) {
	previousVersion := version
	version = "v8.0.0-rc1"
	defer func() { version = previousVersion }()
	root, source, _ := initRecoveryUpdateRepo(t)
	os.MkdirAll(filepath.Join(root, "updater"), 0700)
	os.WriteFile(filepath.Join(root, "updater", "upgrade-readiness.json"), []byte(`{"schema_version":1,"target_version":"8.0.0","min_source_version":"7.7.7","account_migration":{"state":"included","note_id":"account_migration_included"},"cli_min_version":"7.7.6","docker_min":"23.0.0","compose_min":"2.20.0","notes":[]}`), 0600)
	os.WriteFile(filepath.Join(root, "admin_ui", "backend", "main.py"), []byte("app = FastAPI(version=\"8.0.0\")\n"), 0600)
	os.MkdirAll(filepath.Join(root, "scripts"), 0700)
	os.WriteFile(filepath.Join(root, "scripts", "ava-upgrade-backup.sh"), []byte("different target recovery bytes\n"), 0600)
	runLocalGit(t, "add", "updater/upgrade-readiness.json", "admin_ui/backend/main.py", "scripts/ava-upgrade-backup.sh")
	runLocalGit(t, "commit", "-m", "different major target closure")
	target, _ := gitRevParse("HEAD")
	runLocalGit(t, "reset", "--hard", source)
	os.MkdirAll(filepath.Join(root, "data"), 0755)
	socketDir, err := os.MkdirTemp("/tmp", "prep-sock-")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { os.RemoveAll(socketDir) })
	socketPath := filepath.Join(socketDir, "docker.sock")
	listener, err := net.Listen("unix", socketPath)
	if err != nil {
		t.Fatal(err)
	}
	defer listener.Close()
	t.Setenv("DOCKER_HOST", "unix://"+socketPath)
	bin := t.TempDir()
	docker := `#!/usr/bin/env python3
import json,os,sys
root=os.environ['PREP_FIXTURE_ROOT'];p='com.docker.compose.'
rows=[]
for service,ident,image in [('admin_ui','a'*64,'c'*64),('ai_engine','b'*64,'d'*64)]:
 labels={p+'project':'ava',p+'project.working_dir':root,p+'project.config_files':root+'/docker-compose.yml',p+'service':service,p+'oneoff':'False'}
 rows.append({'Id':ident,'Image':'sha256:'+image,'Name':'/'+service,'Config':{'Labels':labels,'Env':[]},'State':{'Status':'running','Running':True,'Pid':123},'HostConfig':{'NetworkMode':'host'},'Mounts':[{'Type':'bind','Source':root if service=='admin_ui' else root+'/config','Destination':'/app/project' if service=='admin_ui' else '/app/config'}]})
if sys.argv[1]=='info':print(json.dumps({'OSType':'linux','OperatingSystem':'Debian','ID':'daemon','ServerVersion':'24.0.0'}))
elif sys.argv[1]=='ps':print('\n'.join(row['Id'] for row in rows))
elif sys.argv[1]=='inspect':print(json.dumps(rows))
else:raise SystemExit(2)
`
	os.WriteFile(filepath.Join(bin, "docker"), []byte(docker), 0700)
	t.Setenv("PATH", bin+string(os.PathListSeparator)+os.Getenv("PATH"))
	t.Setenv("PREP_FIXTURE_ROOT", root)
	if _, err := os.Stat(filepath.Join(root, "docker-compose.yml")); os.IsNotExist(err) {
		os.WriteFile(filepath.Join(root, "docker-compose.yml"), []byte("services: {}\n"), 0600)
	}
	modules := map[string]string{}
	for _, name := range []string{"scripts/ava-upgrade-backup.sh", "scripts/ava-restore-7x.sh", "scripts/upgrade_recovery/backup.py", "scripts/upgrade_recovery/restore.py", "scripts/upgrade_recovery/common.py", "scripts/upgrade_recovery/images.py", "scripts/upgrade_recovery/volumes.py", "scripts/upgrade_recovery/host_command.py", "scripts/upgrade_recovery/backup_receipt.py"} {
		modules[name] = strings.Repeat("f", 64)
	}
	tool := map[string]any{"schema_version": 1, "release": "v7.7.6", "commit": source, "modules_sha256": modules}
	toolRaw, _ := json.Marshal(tool)
	oldTool := prepare8.ToolIdentity
	prepare8.ToolIdentity = string(toolRaw)
	t.Cleanup(func() { prepare8.ToolIdentity = oldTool })
	bundle := t.TempDir()
	for name, contents := range prepare8.Bundle() {
		os.WriteFile(filepath.Join(bundle, name), []byte(contents), 0600)
	}
	setup := `import importlib.util,json,os,sys
from pathlib import Path
spec=importlib.util.spec_from_file_location('host',sys.argv[1]);h=importlib.util.module_from_spec(spec);spec.loader.exec_module(h)
root=Path(sys.argv[2]);source,target=sys.argv[3:5]
tool=json.loads(Path(sys.argv[1]).with_name('tool-identity.json').read_bytes());tool.pop('schema_version')
s=h.Sources(root);runtime=h.snapshot(root,host_processes=False);chosen=runtime['selection']
inventory=s.inventory(chosen['ordered_compose_files']+chosen['ordered_environment_files']+['.env','config/ai-agent.yaml','config/ai-agent.local.yaml']);configuration=h.receipt.binding.configuration_binding(inventory,chosen);s.close()
selection=dict(schema_version=1,mode='stable',ref='v8.0.0')
binding=dict(install_path=str(root),source_commit=source,target_ref='v8.0.0',target_commit=target,daemon_id=chosen['daemon_id'],project=chosen['project'],selection_sha256=h.receipt.binding.digest_json(dict(schema_version=1,updates=selection,compose_selection_sha256=chosen['selection_sha256'])),prior_runtime_sha256=chosen['prior_runtime_sha256'],configuration=configuration,tool_sha256=h.receipt.binding.digest_json(tool),readiness_evidence_sha256=h.hashlib.sha256(h.read_tree(root,target,h.readiness.EVIDENCE_PATH,32768)).hexdigest())
now=h.stamp();request=dict(schema_version=1,generation=h.record.generation(binding),own_backup_acknowledged=False,request_id='1'*32)
value=h.record.make_record(request,binding,{},dict(state='none'),now=now)
prep=root/'data/upgrade-prep';prep.mkdir(mode=0o755);h.record.write_record(prep,value,owner_uid=os.geteuid(),now=now)
directory=h.state_directory(root,'.agent/updates/jobs',os.geteuid(),create=True)
job=dict(job_id='2'*32,status='running',prep_record_id=value['record_id'],prep_request_id=value['request_id'],source_commit=source,target_commit=target,prep_mode='stable',backup_state='none')
h.write_job(directory,job,os.geteuid());print(value['record_id'])
`
	output, err := exec.Command("python3", "-I", "-B", "-c", setup, filepath.Join(bundle, "host.py"), root, source, target).CombinedOutput()
	if err != nil {
		t.Fatalf("fixture preparation failed: %v %s", err, output)
	}
	recordID := strings.TrimSpace(string(output))
	controlPath := filepath.Join(root, ".agent", "updates", "control.lock")
	controlFile, err := os.OpenFile(controlPath, os.O_CREATE|os.O_RDWR, 0660)
	if err != nil {
		t.Fatal(err)
	}
	defer controlFile.Close()
	controlFile.Chmod(0660)
	if err := lockUpdateFile(controlFile); err != nil {
		t.Fatal(err)
	}
	saved, saveErr := unix.Dup(201)
	if err := unix.Dup2(int(controlFile.Fd()), 201); err != nil {
		t.Fatal(err)
	}
	defer func() {
		if saveErr == nil {
			unix.Dup2(saved, 201)
			unix.Close(saved)
		} else {
			unix.Close(201)
		}
	}()
	var release func()
	options := preparationOptions{Root: root, Operation: "runner", Ref: "v8.0.0", Commit: target, Mode: "stable", JobID: strings.Repeat("2", 32), RecordID: recordID, AcquireLease: func() (func(), error) { var err error; release, err = acquireUpdateLock(root); return release, err }}
	raw, err := executePreparation(options)
	if release != nil {
		defer release()
	}
	if err != nil {
		t.Fatal(err)
	}
	var admitted preparationAdmission
	if json.Unmarshal(raw, &admitted) != nil || admitted.SourceCommit != source || admitted.TargetCommit != target {
		t.Fatalf("wrong consumed transition: %s", raw)
	}
	if other, err := acquireUpdateLock(root); err == nil {
		other()
		t.Fatal("Go did not retain the update lease after the child exited")
	}
}

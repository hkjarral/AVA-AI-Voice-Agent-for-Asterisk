package prepare8

import (
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"
)

func TestMetadataMatchesActualAdminParserAcrossGoldenYAML(t *testing.T) {
	raw, err := os.ReadFile("testdata/yaml_metadata.json")
	if err != nil {
		t.Fatal(err)
	}
	var cases []string
	if json.Unmarshal(raw, &cases) != nil {
		t.Fatal("invalid fixture")
	}
	python := os.Getenv("AAVA_PREP_TEST_PYTHON")
	if python == "" {
		t.Skip("set AAVA_PREP_TEST_PYTHON to the qualified Admin Python for paired parser qualification")
	}
	root, err := filepath.Abs("../../..")
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	code := `import json,sys
sys.path.insert(0,sys.argv[1])
from services.upgrade_prep_inputs import parse_metadata
with open(sys.argv[2]) as fixture: cases=json.load(fixture)
print(json.dumps([parse_metadata(text) for text in cases],sort_keys=True))`
	command := exec.CommandContext(ctx, python, "-I", "-B", "-c", code, filepath.Join(root, "admin_ui/backend"), filepath.Join(root, "cli/internal/prepare8/testdata/yaml_metadata.json"))
	command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	output, err := command.Output()
	if err != nil {
		t.Fatal("actual Admin parser fixture failed", err)
	}
	var expected []map[string]any
	if json.Unmarshal(output, &expected) != nil || len(expected) != len(cases) {
		t.Fatal("invalid actual-parser metadata")
	}
	for index, text := range cases {
		actual := ParseYAMLMetadata([]byte(text))
		encoded, _ := json.Marshal(actual)
		var normalized map[string]any
		_ = json.Unmarshal(encoded, &normalized)
		if !reflect.DeepEqual(normalized, expected[index]) {
			t.Errorf("case%d metadata mismatch: Go=%s Admin=%v", index, encoded, expected[index])
		}
		if strings.Contains(string(encoded), "synthetic-private") || strings.Contains(string(encoded), "prompt") {
			t.Fatal("metadata leaked fixture source")
		}
	}
}

func TestNativeMetadataMatchesQualifiedGoldenWithoutPython(t *testing.T) {
	raw, err := os.ReadFile("testdata/yaml_metadata.json")
	if err != nil {
		t.Fatal(err)
	}
	expectedRaw, err := os.ReadFile("testdata/yaml_metadata_expected.json")
	if err != nil {
		t.Fatal(err)
	}
	var sources []string
	var expected []map[string]any
	if json.Unmarshal(raw, &sources) != nil || json.Unmarshal(expectedRaw, &expected) != nil || len(sources) != len(expected) {
		t.Fatal("invalid qualified golden")
	}
	for index, source := range sources {
		actual, _ := json.Marshal(ParseYAMLMetadata([]byte(source)))
		var normalized map[string]any
		_ = json.Unmarshal(actual, &normalized)
		if !reflect.DeepEqual(normalized, expected[index]) {
			t.Errorf("native golden case%d differs", index)
		}
	}
}

func TestPairedParserLaneIsExplicitAndBadInterpreterCannotSkip(t *testing.T) {
	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	tests := []struct {
		name        string
		interpreter string
		success     bool
	}{
		{"unset", "", true}, {"explicit-unavailable", "/synthetic/unavailable-python", false},
	}
	if qualified := os.Getenv("AAVA_PREP_TEST_PYTHON"); qualified != "" {
		// -S removes site-packages from the actual qualified interpreter. An
		// explicit lane missing PyYAML must fail, never skip or find another Python.
		wrapper := filepath.Join(t.TempDir(), "without-site-packages")
		quoted := "'" + strings.ReplaceAll(qualified, "'", "'\"'\"'") + "'"
		if err := os.WriteFile(wrapper, []byte("#!/bin/sh\nexec "+quoted+" -S \"$@\"\n"), 0700); err != nil {
			t.Fatal(err)
		}
		tests = append(tests, struct {
			name        string
			interpreter string
			success     bool
		}{"explicit-missing-dependency", wrapper, false})
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			defer cancel()
			command := exec.CommandContext(ctx, executable, "-test.run=^TestMetadataMatchesActualAdminParserAcrossGoldenYAML$", "-test.v")
			command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
			if test.interpreter != "" {
				command.Env = append(command.Env, "AAVA_PREP_TEST_PYTHON="+test.interpreter)
			}
			output, err := command.CombinedOutput()
			if test.success && (err != nil || !strings.Contains(string(output), "SKIP")) {
				t.Fatal("unqualified host Python was implicitly required")
			}
			if !test.success && (err == nil || strings.Contains(string(output), "SKIP")) {
				t.Fatal("explicit bad interpreter did not fail the paired lane")
			}
		})
	}
}

func TestEndpointHostWitness(t *testing.T) {
	cases := []struct{ endpoint, family string }{
		{"https://api.openai.com/v1", "openai"}, {"https://api.groq.com", "groq"},
		{"https://api.minimax.io", "minimax"}, {"https://api.minimaxi.com", "minimax"}, {"https://api.telnyx.com", "telnyx"},
		{"HTTPS://API.OPENAI.COM:invalid/v1", "openai"}, {"//synthetic-private:pw@api.openai.com", "openai"},
		{"https://用户@api.openai.com", "openai"}, {"https://api.mİnimax.io", ""}, {"https://api.openai.com./", ""},
		{"https://api.openai.com.synthetic.invalid", ""}, {"api.openai.com", ""},
		{"https://api.openai.com＠synthetic.invalid", ""}, {"https://synthetic.invalid／@api.openai.com", ""},
		{"https://[bad]@api.openai.com", ""}, {"https://[::1]@api.openai.com", ""}, {"https://[api.openai.com]", ""}, {"https://api.openai.com\\evil", ""},
		{"\x01https://api.ope\tnai.com", "openai"}, {"", ""},
	}
	for _, test := range cases {
		source, _ := json.Marshal(test.endpoint)
		metadata := ParseYAMLMetadata([]byte("providers: {fixture: {type: openai, base_url: " + string(source) + "}}"))
		providers := metadata["providers"].([]map[string]any)
		token := providers[0]["fields"].(map[string]any)["base_url"].(map[string]any)
		members, ok := token["host_membership"].(map[string]bool)
		if !ok {
			t.Fatalf("missing static host witness")
		}
		for _, family := range []string{"openai", "groq", "minimax", "telnyx"} {
			if members[family] != (test.family == family) {
				t.Errorf("endpoint case %q family %s mismatch", test.endpoint, family)
			}
		}
	}
}

func TestEndpointDefaultUnknownHostWitness(t *testing.T) {
	for _, endpoint := range []string{"${FIXTURE:-https://api.openai.com}", "${FIXTURE:-}", "${FIXTURE}"} {
		source, _ := json.Marshal(endpoint)
		metadata := ParseYAMLMetadata([]byte("providers: {fixture: {base_url: " + string(source) + "}}"))
		token := metadata["providers"].([]map[string]any)[0]["fields"].(map[string]any)["base_url"].(map[string]any)
		if _, exists := token["host_membership"]; exists {
			t.Fatal("dynamic endpoint has guessed host witness")
		}
		if endpoint == "${FIXTURE:-https://api.openai.com}" {
			if _, exists := token["endpoint_configured"]; !exists {
				t.Fatal("safe default endpoint lost presence token")
			}
		} else if !reflect.DeepEqual(token, ambiguous()) {
			t.Fatal("dynamic endpoint without a nonempty default claimed presence or absence")
		}
	}
}

// Exercise native CLI parser output through the canonical Python assessor, then
// compare with the actual Admin parser on identical source and process facts.
func TestNativeEndpointReportParity(t *testing.T) {
	python := os.Getenv("AAVA_PREP_TEST_PYTHON")
	if python == "" {
		t.Skip("set AAVA_PREP_TEST_PYTHON for actual report parity")
	}
	root, err := filepath.Abs("../../..")
	if err != nil {
		t.Fatal(err)
	}
	probes := []struct {
		name, url, key, expected string
		present                  bool
	}{
		{"fixture_llm", "https://api.groq.com/openai/v1", "${GROQ_API_KEY}", "config_credentials_missing", true},
		{"deepseek_llm", "https://api.deepseek.com/v1", "${DEEPSEEK_API_KEY}", "config_credentials_missing", true},
		{"native_llm", "http://127.0.0.1:8080/v1", "not-needed", "config_agents_compatible", false},
		{"fixture_llm", "https://api.openai.com/v1", "discarded", "config_agents_compatible", true},
		{"fixture_llm", "${ENDPOINT:-https://api.openai.com}", "discarded", "config_credentials_unavailable", true},
		{"fixture_llm", "${ENDPOINT:-}", "discarded", "config_metadata_ambiguous", true},
	}
	payload := []map[string]any{}
	for _, p := range probes {
		endpoint, _ := json.Marshal(p.url)
		key, _ := json.Marshal(p.key)
		source := "providers: {" + p.name + ": {type: openai, chat_base_url: " + string(endpoint) + ", api_key: " + string(key) + "}, local: {type: local}}\npipelines: {fixture: {stt: local_stt, llm: " + p.name + ", tts: local_tts}}"
		payload = append(payload, map[string]any{"text": source, "metadata": ParseYAMLMetadata([]byte(source)), "present": p.present, "expected": p.expected})
	}
	data, _ := json.Marshal(payload)
	code := `import json,sys,importlib.util
from pathlib import Path
root=Path(sys.argv[1]);sys.path.insert(0,str(root/'admin_ui/backend'))
from services.upgrade_prep_inputs import parse_metadata
spec=importlib.util.spec_from_file_location('report',root/'cli/internal/prepare8/report.py')
report=importlib.util.module_from_spec(spec);spec.loader.exec_module(report)
stamp='2026-12-01T00:00:00Z'
roster={'source_state':'observed','migration_complete':True,'rows':[{'slug':'fixture','active':True,'default':True,'provider':None,'pipeline':'fixture'}]}
for index,case in enumerate(json.load(sys.stdin)):
 source={'schema_version':1,'main':parse_metadata(case['text']),'local':{'schema_version':1,'source_state':'missing'},'external':{'schema_version':1,'source_state':'observed','contexts':[]}}
 requirements=report.configuration_requirements(source,roster)
 assert requirements['source_state']=='observed',(index,requirements)
 names=set(requirements.get('environment_names',[]))|({'OPENAI_API_KEY'} if case['present'] else set())
 process={name:({'state':'nonempty','nonblank':True} if name=='OPENAI_API_KEY' and case['present'] else {'state':'unset'}) for name in names}
 source['schema_version']=2
 source['environment']={'schema_version':2,'source_state':'observed','process_profile':'engine_container','process':process,'file':{'schema_version':1,'source_state':'observed','parser_profile':'python_dotenv_last_binding','values':{name:{'state':'unset'} for name in names}}}
 admin=report.assess_configuration(source,roster,checked_at=stamp)
 assert source['main']==case['metadata'],index
 source['main']=case['metadata']
 native=report.assess_configuration(source,roster,checked_at=stamp)
 assert native==admin,(index,native,admin)
 assert native['reason']==case['expected'],(index,native)
 if index==5:
  assert native['state']=='not_observed',native
  for provider in source['main']['providers']:
   if provider['name']=={'value':'fixture_llm'}:
    provider['fields']['chat_base_url']={'endpoint_configured':False}
  previous=report.assess_configuration(source,roster,checked_at=stamp)
  assert previous['state']==native['state'],(previous,native)
  print('empty default previous/current conservative reasons:',previous['reason'],native['reason'])
print('6 native/Admin metadata and report probes passed')`
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	command := exec.CommandContext(ctx, python, "-I", "-B", "-c", code, root)
	command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	command.Stdin = strings.NewReader(string(data))
	output, err := command.CombinedOutput()
	if err != nil {
		t.Fatalf("actual report parity failed: %s %v", output, err)
	}
	t.Log(string(output))
}

func TestPipelineOrderIncludesMergedDeclarations(t *testing.T) {
	source := "a: &a {shared: {llm: local_llm}, first: {llm: local_llm}}\nb: &b {shared: {llm: other_llm}, second: {llm: local_llm}}\npipelines: {<<: [*a, *b], tail: {llm: local_llm}}"
	metadata := ParseYAMLMetadata([]byte(source))
	if !reflect.DeepEqual(metadata["pipeline_order"], []string{"shared", "second", "first", "tail"}) {
		t.Fatalf("pipeline declaration order absent or changed: %v", metadata["pipeline_order"])
	}
}

func TestNativePipelineOrderMergeMatchesAdmin(t *testing.T) {
	python := os.Getenv("AAVA_PREP_TEST_PYTHON")
	if python == "" {
		if os.Getenv("CI") == "true" {
			t.Fatal("AAVA_PREP_TEST_PYTHON is required in CI")
		}
		t.Skip("set paired parser interpreter")
	}
	root, err := filepath.Abs("../../..")
	if err != nil {
		t.Fatal(err)
	}
	main := "pipelines: {a: {llm: a_llm}, b: {llm: b_llm}, c: {llm: c_llm}}"
	local := "pipelines: {b: {llm: changed_llm}, a: null, d: {llm: d_llm}}"
	payload, _ := json.Marshal(map[string]any{"main_text": main, "local_text": local, "main": ParseYAMLMetadata([]byte(main)), "local": ParseYAMLMetadata([]byte(local))})
	code := `import json,sys,importlib.util
from pathlib import Path
root=Path(sys.argv[1]);sys.path.insert(0,str(root/'admin_ui/backend'))
from services.upgrade_prep_inputs import parse_metadata
spec=importlib.util.spec_from_file_location('report',root/'cli/internal/prepare8/report.py')
report=importlib.util.module_from_spec(spec);spec.loader.exec_module(report)
case=json.load(sys.stdin)
for role in ('main','local'):
 assert case[role]==parse_metadata(case[role+'_text']),role
native=report.combine_config_metadata(case['main'],case['local'])
assert native['model']['pipeline_order']==['b','c','d'],native
assert 'a' not in native['model']['pipelines']
assert native['model']['pipelines']['b']['llm']=={'value':'changed_llm'}
print('native/Admin merged declaration order and deletion parity passed')`
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	command := exec.CommandContext(ctx, python, "-I", "-B", "-c", code, root)
	command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	command.Stdin = strings.NewReader(string(payload))
	output, err := command.CombinedOutput()
	if err != nil {
		t.Fatalf("native ordered merge parity failed: %s %v", output, err)
	}
	t.Log(string(output))
}

func TestNativePipelineOrderMergeInterpreterIsRequiredInCI(t *testing.T) {
	executable, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	for _, ci := range []bool{false, true} {
		name := "local-unqualified"
		if ci {
			name = "ci-unqualified"
		}
		t.Run(name, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			defer cancel()
			command := exec.CommandContext(ctx, executable, "-test.run=^TestNativePipelineOrderMergeMatchesAdmin$", "-test.v")
			command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
			if ci {
				command.Env = append(command.Env, "CI=true")
			}
			output, err := command.CombinedOutput()
			if ci {
				if err == nil || strings.Contains(string(output), "SKIP") || !strings.Contains(string(output), "AAVA_PREP_TEST_PYTHON is required in CI") {
					t.Fatalf("CI paired lane silently skipped: %s", output)
				}
			} else if err != nil || !strings.Contains(string(output), "SKIP") {
				t.Fatalf("ordinary local unqualified lane cannot skip: %s", output)
			}
		})
	}
}

func TestNativePipelineAliasOrderMatchesAdmin(t *testing.T) {
	python := os.Getenv("AAVA_PREP_TEST_PYTHON")
	if python == "" {
		t.Skip("set paired parser interpreter")
	}
	root, err := filepath.Abs("../../..")
	if err != nil {
		t.Fatal(err)
	}
	sources := []string{
		"anchor: &key first\npipelines: {*key: {stt: local_stt, llm: local_llm, tts: local_tts}, second: {llm: other_llm}}",
		"pipelines: {first: {stt: local_stt, llm: local_llm, tts: local_tts}, second: {llm: other_llm}}",
		"anchor: &key first\nbase: &base {*key: {stt: local_stt, llm: local_llm, tts: local_tts}}\npipelines: {<<: *base, second: {llm: other_llm}}",
	}
	payload := []map[string]any{}
	for _, source := range sources {
		source = "providers: {local: {type: local}}\n" + source
		payload = append(payload, map[string]any{"text": source, "metadata": ParseYAMLMetadata([]byte(source))})
	}
	data, _ := json.Marshal(payload)
	code := `import json,sys,importlib.util
from pathlib import Path
root=Path(sys.argv[1]);sys.path.insert(0,str(root/'admin_ui/backend'))
from services.upgrade_prep_inputs import parse_metadata
spec=importlib.util.spec_from_file_location('report',root/'cli/internal/prepare8/report.py')
report=importlib.util.module_from_spec(spec);spec.loader.exec_module(report)
for index,case in enumerate(json.load(sys.stdin)):
 admin=parse_metadata(case['text'])
 assert case['metadata']==admin,(index,case['metadata'],admin)
 assert admin['pipeline_order']==['first','second']
 for local in ({'schema_version':1,'source_state':'missing'},parse_metadata('pipelines: {first: {llm: changed_llm}, second: null, third: {stt: local_stt, llm: local_llm, tts: local_tts}}')):
  native=report.combine_config_metadata(case['metadata'],local)
  expected=report.combine_config_metadata(admin,local)
  assert native==expected,(index,native,expected)
  assert native['source_state']=='observed',native
  assert native['model']['pipeline_order']==(['first','second'] if local['source_state']=='missing' else ['first','third'])
 roster={'source_state':'observed','migration_complete':True,'rows':[{'slug':'fixture','active':True,'default':True,'provider':None,'pipeline':None}]}
 source={'schema_version':2,'main':admin,'local':{'schema_version':1,'source_state':'missing'},'external':{'schema_version':1,'source_state':'observed','contexts':[]},'environment':{'schema_version':2,'source_state':'observed','process_profile':'engine_container','process':{},'file':{'schema_version':1,'source_state':'observed','parser_profile':'python_dotenv_last_binding','values':{}}}}
 expected=report.assess_configuration(source,roster,checked_at='2026-12-01T00:00:00Z')
 source['main']=case['metadata']
 actual=report.assess_configuration(source,roster,checked_at='2026-12-01T00:00:00Z')
 assert actual==expected,(index,actual,expected)
 assert actual['reason']=='config_agents_compatible',(index,actual)
print('3 native/Admin metadata, 6 shared-report merge and 3 first-pipeline assessment probes passed')`
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	command := exec.CommandContext(ctx, python, "-I", "-B", "-c", code, root)
	command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	command.Stdin = strings.NewReader(string(data))
	output, err := command.CombinedOutput()
	if err != nil {
		t.Fatalf("alias parser/report parity failed: %s %v", output, err)
	}
	t.Log(string(output))
}

func TestNativePipelineAliasKeyValidation(t *testing.T) {
	duplicate := ParseYAMLMetadata([]byte("anchor: &key first\npipelines: {*key: {llm: local_llm}, first: {llm: other_llm}}"))
	if !reflect.DeepEqual(duplicate["pipeline_order"], []string{"first"}) {
		t.Fatalf("alias duplicate order not unique: %v", duplicate)
	}

	for _, source := range []string{
		"pipelines: {*undefined: {llm: local_llm}}",
		"anchor: &key [first]\npipelines: {*key: {llm: local_llm}}",
		"anchor: &key " + strings.Repeat("a", 129) + "\npipelines: {*key: {llm: local_llm}}",
		"anchor: &key {self: *key}\npipelines: {*key: {llm: local_llm}}",
	} {
		metadata := ParseYAMLMetadata([]byte(source))
		if order, ok := metadata["pipeline_order"]; ok {
			t.Fatalf("invalid alias produced pipeline order: %v", order)
		}
	}
}

func TestBlockCredentialReferenceProjection(t *testing.T) {
	payload := []map[string]any{}
	for _, style := range []string{"|", ">", "|-", ">-"} {
		for _, value := range []string{"${CUSTOM_KEY}", "${CUSTOM_KEY:-fallback}", "synthetic-literal"} {
			source := "providers:\n fixture:\n  api_key: " + style + "\n    " + value + "\n"
			metadata := ParseYAMLMetadata([]byte(source))
			payload = append(payload, map[string]any{"text": source, "metadata": metadata})
			token := metadata["providers"].([]map[string]any)[0]["fields"].(map[string]any)["api_key"]
			expected := any(ambiguous())
			if value == "synthetic-literal" {
				expected = map[string]any{"literal_present": true}
			}
			if !reflect.DeepEqual(token, expected) {
				t.Errorf("style %s reference %t: %v", style, value != "synthetic-literal", token)
			}
		}
	}

	python := os.Getenv("AAVA_PREP_TEST_PYTHON")
	if python == "" {
		return
	}
	root, err := filepath.Abs("../../..")
	if err != nil {
		t.Fatal(err)
	}
	data, _ := json.Marshal(payload)
	code := `import json,sys
sys.path.insert(0,sys.argv[1])
from services.upgrade_prep_inputs import parse_metadata
for index,case in enumerate(json.load(sys.stdin)):
 assert parse_metadata(case['text'])==case['metadata'],index
print('12 block style/reference native/Admin metadata cases passed')`
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	command := exec.CommandContext(ctx, python, "-I", "-B", "-c", code, filepath.Join(root, "admin_ui/backend"))
	command.Env = []string{"PATH=/usr/bin:/bin", "LC_ALL=C"}
	command.Stdin = strings.NewReader(string(data))
	output, err := command.CombinedOutput()
	if err != nil {
		t.Fatalf("paired block projection failed: %s %v", output, err)
	}
	t.Log(string(output))
}

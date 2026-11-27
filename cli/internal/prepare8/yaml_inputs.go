package prepare8

import (
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"regexp"
	"sort"
	"strings"
	"unicode/utf8"

	"github.com/hkjarral/ava-ai-voice-agent-for-asterisk/cli/internal/configmerge"
	"gopkg.in/yaml.v3"
)

const maxMetadataEntries = 1000

var identifierPattern = regexp.MustCompile(`^[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}$`)
var environmentPattern = regexp.MustCompile(`^[A-Za-z_][A-Za-z0-9_]{0,127}$`)
var contextNamePattern = regexp.MustCompile(`^[\pL\pN_ -]{1,256}$`)
var credentialReference = regexp.MustCompile(`^\$\{([A-Za-z_][A-Za-z0-9_]{0,127})(?::([-=])([^}]*))?\}$`)
var legacyScalars = map[string]bool{"yes": true, "no": true, "on": true, "off": true, "y": true, "n": true}
var metadataFields = map[string]map[string]string{
	"providers": {"type": "identifier", "enabled": "boolean", "use_vertex_ai": "boolean", "api_key": "credential", "agent_id": "credential", "api_key_env": "environment", "agent_id_env": "environment", "api_key_file": "file", "agent_id_file": "file", "credentials_path": "file", "capabilities": "capabilities", "base_url": "endpoint", "ws_url": "endpoint", "chat_base_url": "endpoint", "tts_base_url": "endpoint", "realtime_base_url": "endpoint"},
	"pipelines": {"provider": "identifier", "options": "options", "enabled": "boolean", "stt": "identifier", "llm": "identifier", "tts": "identifier"},
	"contexts":  {"provider": "identifier", "pipeline": "identifier"},
}

func dereference(node *yaml.Node) *yaml.Node {
	for count := 0; node.Kind == yaml.AliasNode && node.Alias != nil && count < 32; count++ {
		node = node.Alias
	}
	return node
}
func ambiguous() map[string]any { return map[string]any{"typing": "ambiguous"} }
func metadataAtom(original *yaml.Node, kind string) any {
	node := dereference(original)
	if node.Kind != yaml.ScalarNode {
		return ambiguous()
	}
	if node.Tag == "!!null" {
		return nil
	}
	raw := node.Value
	if utf8.RuneCountInString(raw) > 256 {
		return ambiguous()
	}
	lower := strings.ToLower(raw)
	if kind == "boolean" {
		if node.Tag == "!!bool" && (lower == "true" || lower == "false") {
			return map[string]any{"value": lower == "true"}
		}
		return ambiguous()
	}
	quoted := node.Style&(yaml.SingleQuotedStyle|yaml.DoubleQuotedStyle) != 0
	if node.Tag != "!!str" || !quoted && legacyScalars[lower] || strings.Contains(raw, "${") {
		return ambiguous()
	}
	pattern := identifierPattern
	if kind == "environment" {
		pattern = environmentPattern
	} else if kind == "context_name" {
		pattern = contextNamePattern
	}
	if !pattern.MatchString(raw) {
		return ambiguous()
	}
	return map[string]any{"value": raw}
}
func credentialMetadata(original *yaml.Node) any {
	node := dereference(original)
	if node.Kind == yaml.ScalarNode && node.Tag == "!!null" {
		return nil
	}
	if node.Kind != yaml.ScalarNode || node.Tag != "!!str" {
		return ambiguous()
	}
	raw := strings.TrimSpace(node.Value)
	if utf8.RuneCountInString(node.Value) > 16384 {
		return ambiguous()
	}
	if match := credentialReference.FindStringSubmatch(raw); match != nil {
		if node.Value != raw {
			return ambiguous()
		}
		kind := "bare"
		if match[2] != "" {
			kind = "default"
		}
		safe := true
		for _, char := range match[3] {
			if char < 32 || char > 126 || strings.ContainsRune("\\\"'$", char) {
				safe = false
			}
		}
		return map[string]any{"environment": match[1], "default_present": strings.TrimSpace(match[3]) != "",
			"reference_kind": kind, "quoted": node.Style&(yaml.SingleQuotedStyle|yaml.DoubleQuotedStyle) != 0,
			"default_raw_nonempty": match[3] != "", "default_safe": safe}
	}
	quoted := node.Style&(yaml.SingleQuotedStyle|yaml.DoubleQuotedStyle) != 0
	if strings.Contains(raw, "$") || !quoted && legacyScalars[strings.ToLower(raw)] {
		return ambiguous()
	}
	if node.Value != "" && raw == "" {
		return map[string]any{"literal_present": false, "raw_nonempty": true}
	}
	return map[string]any{"literal_present": raw != ""}
}

// Native string-key decoding is essential: yaml.v3 merge precedence is keyed
// by native strings. Custom map-key types interfere with its override checks.
var errMetadataTooLarge = errors.New("metadata exceeds bounds")

func nativeMapping(node *yaml.Node) (map[string]yaml.Node, error) {
	node = dereference(node)
	if node.Kind != yaml.MappingNode {
		return nil, errors.New("invalid metadata mapping")
	}
	result := map[string]yaml.Node{}
	if err := node.Decode(&result); err != nil {
		return nil, err
	}
	if len(result) > maxMetadataEntries {
		return nil, errMetadataTooLarge
	}
	return result, nil
}

// Only key provenance is inspected here; the native decoder owns all value
// merge/anchor semantics. Ambiguous declaration keys cannot be merged safely.
func ambiguousDeclarationKeys(original *yaml.Node, kind string, budget *int, depth int) (bool, error) {
	*budget--
	if *budget < 0 || depth > 32 {
		return false, errMetadataTooLarge
	}
	node := dereference(original)
	if node.Kind == yaml.SequenceNode {
		for _, child := range node.Content {
			bad, err := ambiguousDeclarationKeys(child, kind, budget, depth+1)
			if bad || err != nil {
				return bad, err
			}
		}
		return false, nil
	}
	if node.Kind != yaml.MappingNode {
		return false, errors.New("invalid metadata mapping")
	}
	for index := 0; index < len(node.Content); index += 2 {
		key := node.Content[index]
		if key.Value == "<<" && key.ShortTag() == "!!merge" {
			bad, err := ambiguousDeclarationKeys(node.Content[index+1], kind, budget, depth+1)
			if bad || err != nil {
				return bad, err
			}
			continue
		}
		projected, ok := metadataAtom(key, kind).(map[string]any)
		if !ok || projected["typing"] == "ambiguous" {
			return true, nil
		}
	}
	return false, nil
}
func safeRuntimeTags(node *yaml.Node, seen map[*yaml.Node]bool, budget *int, depth int) error {
	*budget--
	if *budget < 0 || depth > 32 {
		return errMetadataTooLarge
	}
	if seen[node] {
		return nil
	}
	seen[node] = true
	switch node.ShortTag() {
	case "!!map", "!!seq", "!!str", "!!null", "!!bool", "!!int", "!!float", "!!timestamp", "!!binary", "!!omap", "!!pairs", "!!set", "!!merge":
	default:
		return errors.New("unsupported runtime tag")
	}
	for _, child := range node.Content {
		if err := safeRuntimeTags(child, seen, budget, depth+1); err != nil {
			return err
		}
	}
	if node.Alias != nil {
		if err := safeRuntimeTags(node.Alias, seen, budget, depth+1); err != nil {
			return err
		}
	}
	return nil
}

func metadataFailure(err error) map[string]any {
	state := "invalid"
	if errors.Is(err, errMetadataTooLarge) {
		state = "too_large"
	}
	return map[string]any{"schema_version": 1, "source_state": state}
}
func projectMetadataFields(node *yaml.Node, fields map[string]string) (map[string]any, error) {
	values, err := nativeMapping(node)
	if err != nil {
		return nil, err
	}
	selected := map[string]any{}
	for field, value := range values {
		kind, ok := fields[field]
		if !ok {
			continue
		}
		if dereference(&value).Tag == "!!null" {
			selected[field] = nil
			continue
		}
		switch kind {
		case "credential":
			selected[field] = credentialMetadata(&value)
		case "file":
			file := dereference(&value)
			if file.Kind == yaml.ScalarNode && strings.Contains(file.Value, "$") {
				selected[field] = ambiguous()
			} else {
				selected[field] = map[string]any{"file_state": "unknown"}
			}
		case "endpoint":
			endpoint := dereference(&value)
			if endpoint.Kind == yaml.ScalarNode && endpoint.ShortTag() == "!!str" && !strings.Contains(endpoint.Value, "$") {
				selected[field] = map[string]any{"endpoint_configured": strings.TrimSpace(endpoint.Value) != ""}
			} else {
				selected[field] = ambiguous()
			}
		case "options":
			slots, err := nativeMapping(&value)
			if err != nil {
				return nil, err
			}
			options := map[string]any{}
			optionFields := map[string]string{"api_key": "credential", "api_key_env": "environment", "api_key_file": "file", "credentials_path": "file", "base_url": "endpoint", "ws_url": "endpoint"}
			for slot, slotNode := range slots {
				if slot != "stt" && slot != "llm" && slot != "tts" {
					continue
				}
				if dereference(&slotNode).Tag == "!!null" {
					options[slot] = nil
					continue
				}
				selectedSlot, err := projectMetadataFields(&slotNode, optionFields)
				if err != nil {
					return nil, err
				}
				options[slot] = selectedSlot
			}
			selected[field] = options
		case "capabilities":
			sequence := dereference(&value)
			if sequence.Kind != yaml.SequenceNode || len(sequence.Content) > 16 {
				selected[field] = ambiguous()
			} else {
				capabilities := []any{}
				for _, child := range sequence.Content {
					capabilities = append(capabilities, metadataAtom(child, "identifier"))
				}
				selected[field] = capabilities
			}
		default:
			selected[field] = metadataAtom(&value, kind)
		}
	}
	return selected, nil
}

// ParseYAMLMetadata uses the existing runtime parser and emits only fixed,
// bounded metadata. No prompts, credential text, URLs or source errors escape.
// Required-route, merge, credential-presence and readiness rules stay in Python.
func nativeMetadataNode(text []byte) (*yaml.Node, error) {
	if len(text) > 1024*1024 {
		return nil, errMetadataTooLarge
	}
	var document yaml.Node
	decoder := yaml.NewDecoder(bytes.NewReader(text))
	if err := decoder.Decode(&document); err == io.EOF {
		return nil, nil
	} else if err != nil {
		return nil, err
	}
	var extra yaml.Node
	if err := decoder.Decode(&extra); err != io.EOF {
		return nil, errors.New("multiple metadata documents")
	}
	if len(document.Content) == 0 {
		return nil, nil
	}
	if len(document.Content) != 1 {
		return nil, errors.New("invalid metadata document")
	}
	node := document.Content[0]
	budget := 10000
	if err := safeRuntimeTags(node, map[*yaml.Node]bool{}, &budget, 0); err != nil {
		return nil, err
	}
	if node.Kind == yaml.MappingNode {
		if _, err := configmerge.ParseYAML(text); err != nil {
			return nil, err
		}
	}
	return node, nil
}

func retiredDemoMetadata(name string, node *yaml.Node) (map[string]any, error) {
	if strings.TrimSpace(name) != "demo_project_expert" {
		return nil, nil
	}
	fields, err := nativeMapping(node)
	if err != nil {
		return nil, err
	}
	description, ok := fields["description"]
	if !ok {
		return nil, nil
	}
	value := dereference(&description)
	var token any = map[string]any{"value": false}
	if value.Kind == yaml.ScalarNode && value.ShortTag() == "!!str" {
		if strings.Contains(value.Value, "$") {
			token = ambiguous()
		} else {
			token = map[string]any{"value": strings.TrimSpace(value.Value) == "AI agent that answers questions about the Asterisk AI Voice Agent project"}
		}
	}
	return map[string]any{"_retired_demo": token}, nil
}

func ParseYAMLMetadata(text []byte) map[string]any {
	invalid := map[string]any{"schema_version": 1, "source_state": "invalid"}
	node, err := nativeMetadataNode(text)
	if err != nil {
		return metadataFailure(err)
	}
	if node == nil {
		return map[string]any{"schema_version": 1, "source_state": "observed"}
	}
	if node.ShortTag() == "!!null" {
		return map[string]any{"schema_version": 1, "source_state": "observed", "document_null": true}
	}
	root, err := nativeMapping(node)
	if err != nil {
		return metadataFailure(err)
	}
	result := map[string]any{"schema_version": 1, "source_state": "observed"}
	for key, node := range root {
		if key == "default_provider" || key == "active_pipeline" {
			result[key] = metadataAtom(&node, "identifier")
			continue
		}
		fields, ok := metadataFields[key]
		if !ok {
			continue
		}
		if dereference(&node).Tag == "!!null" {
			result[key] = nil
			continue
		}
		nameKind := "identifier"
		if key == "contexts" {
			nameKind = "context_name"
		}
		keyBudget := 10000
		badKeys, keyErr := ambiguousDeclarationKeys(&node, nameKind, &keyBudget, 0)
		if errors.Is(keyErr, errMetadataTooLarge) {
			return map[string]any{"schema_version": 1, "source_state": "too_large"}
		}
		if keyErr != nil {
			return invalid
		}
		if badKeys {
			result[key] = ambiguous()
			continue
		}
		declarations, err := nativeMapping(&node)
		if errors.Is(err, errMetadataTooLarge) {
			return map[string]any{"schema_version": 1, "source_state": "too_large"}
		}
		if err != nil {
			return invalid
		}
		entries := []map[string]any{}
		for name, declaration := range declarations {
			projectedName := any(map[string]any{"value": name})
			entry := map[string]any{"name": projectedName}
			if dereference(&declaration).Tag == "!!null" {
				entry["fields"] = nil
			} else if key == "pipelines" && dereference(&declaration).Kind == yaml.ScalarNode {
				entry["fields"] = map[string]any{"provider_shorthand": metadataAtom(&declaration, "identifier")}
			} else {
				selected, err := projectMetadataFields(&declaration, fields)
				if err != nil {
					return metadataFailure(err)
				}
				if key == "contexts" {
					marker, err := retiredDemoMetadata(name, &declaration)
					if err != nil {
						return metadataFailure(err)
					}
					for field, value := range marker {
						selected[field] = value
					}
				}
				entry["fields"] = selected
			}
			entries = append(entries, entry)
		}
		sort.Slice(entries, func(i, j int) bool {
			a, _ := json.Marshal(entries[i])
			b, _ := json.Marshal(entries[j])
			return string(a) < string(b)
		})
		result[key] = entries
	}
	encoded, err := json.Marshal(result)
	if err != nil {
		return invalid
	}
	if len(encoded) > 256*1024 {
		return map[string]any{"schema_version": 1, "source_state": "too_large"}
	}
	return result
}

// ParseExternalContextMetadata selects only native name/routing facts. Required
// route/merge/readiness decisions remain exclusively in canonical report.py.
func ParseExternalContextMetadata(text []byte) map[string]any {
	unavailable := map[string]any{"schema_version": 1, "source_state": "unavailable"}
	node, err := nativeMetadataNode(text)
	if err != nil {
		return metadataFailure(err)
	}
	if node == nil || node.ShortTag() == "!!null" {
		return map[string]any{"schema_version": 1, "source_state": "observed", "context": nil}
	}
	if node.Kind != yaml.MappingNode {
		return unavailable
	}
	fields, err := nativeMapping(node)
	if err != nil {
		return metadataFailure(err)
	}
	name, ok := fields["name"]
	if !ok {
		return unavailable
	}
	name = *dereference(&name)
	name.Value = strings.TrimSpace(name.Value)
	selectedName, ok := metadataAtom(&name, "context_name").(map[string]any)
	if !ok || len(selectedName) != 1 {
		return unavailable
	}
	value, ok := selectedName["value"].(string)
	if !ok || value == "" {
		return unavailable
	}
	selected, err := projectMetadataFields(node, metadataFields["contexts"])
	if err != nil {
		return metadataFailure(err)
	}
	marker, err := retiredDemoMetadata(value, node)
	if err != nil {
		return metadataFailure(err)
	}
	for field, fact := range marker {
		selected[field] = fact
	}
	return map[string]any{"schema_version": 1, "source_state": "observed", "context": map[string]any{"name": selectedName, "fields": selected}}
}

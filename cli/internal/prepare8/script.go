package prepare8

import _ "embed"

// Script is the canonical stdlib preparation report and isolated census worker.
// Admin packages this same source; no readiness rules are repeated in Go.
//
//go:embed report.py
var Script string

// HostScript observes the installed server and reserves existing update jobs.
//
//go:embed host.py
var HostScript string

// ReadinessScript validates evidence from one resolved target tree.
//
//go:embed readiness.py
var ReadinessScript string

// RecordScript owns the canonical preparation schema and durable writer.
//
//go:embed record.py
var RecordScript string

// Bundle contains trusted program bytes only, never code from the installation.
func Bundle() map[string]string {
	return map[string]string{
		"host.py": HostScript, "report.py": Script, "readiness.py": ReadinessScript,
		"record.py": RecordScript, "receipt.py": ReceiptScript,
		"receipt_binding.py": ReceiptBindingScript, "tool-identity.json": ToolIdentity,
	}
}

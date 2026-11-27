package prepare8

import _ "embed"

// Script is the canonical stdlib preparation report and isolated census worker.
// Admin packages this same source; no readiness rules are repeated in Go.
//
//go:embed report.py
var Script string

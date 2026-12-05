package updatepreflight

import _ "embed"

// Script has no third-party dependencies and survives checkout/rollback.
//
//go:embed probe.py
var Script string

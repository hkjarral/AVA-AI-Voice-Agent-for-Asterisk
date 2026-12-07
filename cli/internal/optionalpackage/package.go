// Package optionalpackage retains the pre-checkout capture helpers in the CLI.
package optionalpackage

import "embed"

//go:embed optional_capture.py optional_rollback.py
var Helpers embed.FS

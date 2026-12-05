package prepare8

import _ "embed"

// ReceiptScript validates bounded completion records without opening archives.
//go:embed receipt.py
var ReceiptScript string

// ReceiptBindingScript is the exact versioned host-tool schema and projection.
//go:embed receipt_binding.py
var ReceiptBindingScript string

// ToolIdentity is generated for a qualified build; {} means unavailable.
//go:embed tool-identity.json
var ToolIdentity string

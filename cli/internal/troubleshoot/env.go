package troubleshoot

import (
	"os"
	"strings"
)

// LoadEnvFile loads environment variables from .env file
func LoadEnvFile() {
	// Try to find .env
	envPath := ".env"
	if _, err := os.Stat(envPath); os.IsNotExist(err) {
		envPath = "../.env"
		if _, err := os.Stat(envPath); os.IsNotExist(err) {
			return // No .env file found
		}
	}

	data, err := os.ReadFile(envPath)
	if err != nil {
		return
	}

	lines := strings.Split(string(data), "\n")
	for _, line := range lines {
		line = strings.TrimSpace(line)
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}

		parts := strings.SplitN(line, "=", 2)
		if len(parts) == 2 {
			key := strings.TrimSpace(parts[0])
			// A project file must not select the destination of an operator's
			// interactive bearer token or nominate a file to send as that token.
			if key == "AAVA_ADMIN_URL" || key == "AAVA_ADMIN_TOKEN" || key == "AAVA_ADMIN_TOKEN_FILE" {
				continue
			}
			value := strings.TrimSpace(parts[1])
			value = strings.Trim(value, "\"'")

			// Only set if not already in environment
			if os.Getenv(key) == "" {
				os.Setenv(key, value)
			}
		}
	}
}

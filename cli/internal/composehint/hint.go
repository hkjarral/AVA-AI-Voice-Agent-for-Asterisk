// Package composehint provides a read-only fallback when installation authority is unknown.
package composehint

// Inspection lists only stack identity and selector labels, never container Env.
const Inspection = `docker ps -a --filter label=com.docker.compose.project --format '{{.ID}} project={{.Label "com.docker.compose.project"}} directory={{.Label "com.docker.compose.project.working_dir"}} files={{.Label "com.docker.compose.project.config_files"}} environment={{.Label "com.docker.compose.project.environment_file"}}'`

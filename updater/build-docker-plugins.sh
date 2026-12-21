#!/bin/sh
# Build the upstream CLI plugins with fixed Go dependencies until the packaged
# plugins ship these versions. Keep the source, toolchain and cache off the image.
set -eu
export CGO_ENABLED=0 GOTOOLCHAIN=local
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p /out

source_tree() {
    cd "$work"
    go mod download -json "$1@$2" > module.json
    grep -Fq "\"Sum\": \"$3\"" module.json || exit 1
    cp -R "$(go env GOMODCACHE)/$1@$2" "$work/$4"
    cd "$work/$4"
    chmod u+w . go.mod go.sum
}

verify_dep() {
    go version -m "$1" > "$work/deps"
    awk -v module="$2" -v version="$3" \
        '$1 == "dep" && $2 == module && $3 == version { found=1 } END { exit !found }' "$work/deps"
}

buildx=github.com/docker/buildx
source_tree "$buildx" v0.39.1 'h1:s4hM0MAtwEuEIVSHKkPpdo0gxP5FYzJc5/s65jVB2vc=' buildx
go mod edit -require=github.com/moby/go-archive@v0.3.3 -require=golang.org/x/net@v0.64.0
go build -mod=mod -trimpath -ldflags "-s -w -X $buildx/version.Package=$buildx -X $buildx/version.Version=v0.39.1 -X $buildx/version.Revision=334b63fe2bb0f0e89a8fd067704a0d113f57ec25" \
    -o /out/docker-buildx ./cmd/buildx
verify_dep /out/docker-buildx github.com/moby/go-archive v0.3.3
verify_dep /out/docker-buildx golang.org/x/net v0.64.0

compose=github.com/docker/compose/v5
source_tree "$compose" v5.8.1 'h1:b6Y695MqWVstDjC3QWbKq2N8Gd3Au8rt5+qMao00xD8=' compose
go mod edit -require=golang.org/x/net@v0.64.0
go build -mod=mod -trimpath -tags e2e -ldflags "-s -w -X $compose/internal.Version=v5.8.1" \
    -o /out/docker-compose ./cmd
verify_dep /out/docker-compose golang.org/x/net v0.64.0

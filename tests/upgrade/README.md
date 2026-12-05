# Local 7.7.4 upgrade rehearsal

The five routing fixtures and the uniform-provider fixture exercise ordinary v7.7.4 Agent creation, deactivation, default selection and deletion over the signed-in release API. Their YAML files are installed after the API seed so a retained legacy context can coexist with an API-created Agent of the same name. The YAML-only fixture runs the release engine’s normal pre-call context importer against an empty Agent store. Each fixture gets a separate project, private Admin volume and rehearsal-only recovery-password volume. The additional uniform-provider fixture must produce two grouped Agent revisions on upgrade and zero further revisions on re-upgrade. The driver takes a verified copy of all three after stopping the old containers. Subsequent phases reuse the original volumes.

Select a dedicated disposable Linux Docker daemon by its Unix socket and Engine ID. The driver checks both and refuses unrelated containers and volumes. A Lima VM with the Docker template and no host mounts is one way to supply it. Published v7.7.4 images support Linux amd64. Apple Silicon needs working Rosetta or equivalent Linux amd64 emulation. This example starts a separate daemon and builds candidates from a committed tree. The candidate build needs access to the project’s public build dependencies. Fixture containers have no network interface apart from loopback and no host ports or Docker socket.

```sh
export LIMA_HOME="$(mktemp -d -t ava-e1-lima)"
limactl start --tty=false --name=ava-e1 --cpus=3 --memory=5 --disk=30 --vm-type=vz --rosetta --mount-none template:docker
export AVA_E1_SOCKET="unix://$LIMA_HOME/ava-e1/sock/docker.sock"
export DOCKER_CONFIG="$(mktemp -d -t ava-e1-docker)"
docker --host "$AVA_E1_SOCKET" info --format '{{.Name}} {{.OSType}} {{.ID}}'
# Confirm this is the disposable engine before capturing its ID.
export AVA_E1_DAEMON_ID="$(docker --host "$AVA_E1_SOCKET" info --format '{{.ID}}')"
docker --host "$AVA_E1_SOCKET" pull --platform linux/amd64 ghcr.io/hkjarral/asterisk-ai-voice-agent-ai-engine@sha256:b96503afcd60030667f029132348a07e7fe88c0a00902d9573f6a173574247cf
docker --host "$AVA_E1_SOCKET" pull --platform linux/amd64 ghcr.io/hkjarral/asterisk-ai-voice-agent-admin-ui@sha256:8abc8be470c6e48a6f5aa1c4db80adaf206fed714a7a578ea2a266fb92fdde31

# Record the release candidate commit and two image IDs next to the snapshots.
evidence="$(mktemp -d -t ava-e1-evidence)"
git rev-parse HEAD > "$evidence/candidate-commit"
git archive HEAD -o "$evidence/candidate.tar"
limactl copy "$evidence/candidate.tar" ava-e1:/tmp/ava-e1-candidate.tar
limactl shell ava-e1 -- sh -ec '
    test "$(docker info --format "{{.ID}}")" = "$1"
    docker buildx version
    docker build --platform linux/amd64 --iidfile /tmp/ava-e1-engine-id -f Dockerfile - < /tmp/ava-e1-candidate.tar
    docker build --platform linux/amd64 --iidfile /tmp/ava-e1-admin-id -f admin_ui/Dockerfile - < /tmp/ava-e1-candidate.tar
' sh "$AVA_E1_DAEMON_ID"
limactl copy ava-e1:/tmp/ava-e1-engine-id "$evidence/engine-id"
limactl copy ava-e1:/tmp/ava-e1-admin-id "$evidence/admin-id"
run="ava-e1-$(date +%s)"
for phase in before upgrade old-writer rollback forward; do
    python3 tests/upgrade/rehearse.py "$phase" --socket "$AVA_E1_SOCKET" --daemon-id "$AVA_E1_DAEMON_ID" --prefix "$run" --evidence "$evidence" \
        --engine "$(cat "$evidence/engine-id")" --admin "$(cat "$evidence/admin-id")" || break
done
```

Alternatively, set `AVA_E1_ENGINE` and `AVA_E1_ADMIN` to the two immutable image IDs and run `pytest tests/upgrade -m integration` with the same socket. The integration test skips unless all four settings exist. `pytest tests/upgrade -m 'not integration'` exercises the driver’s acceptance checks without Docker.

The old engine receives synthetic channel variables through its ordinary routing resolver, using its own database reader, provider factories and per-call overrides. A source-digest-checked adapter evaluates its inlined pipeline and OpenAI Realtime text decisions without starting media. The candidate uses its production resolution snapshot. Each phase verifies a fresh recovery login and writes a JSON receipt with selected Agent, provider, pipeline, greeting, prompt hash and outcome. The candidate also checks authenticated Change History against persisted group membership, field ownership and the absence of a synthetic credential in the physical journal and SQLite sidecars. Re-upgrade must retain the original revisions and ownership. The old-writer phase clones the upgraded uniform-provider fixture, clears one owned greeting through the real 7.7.4 Admin API, records how the old engine resolves it, and checks its inheritance, external history and repeat-start behavior under 8.0. The other Agent remains a control. The same isolated copy then creates an Agent with untouched blank greeting and prompt through the 8.0 Admin API. Receipts ending in `8x-create-blank` and `7x-read-blank` compare its actual explicitly selected provider greeting and prompt digest, and check that both ownership timestamps and hashes remain NULL.

The driver refuses existing volumes on initial setup and refuses to overwrite evidence. Retain a failed run for investigation. To remove the known labelled volumes after review, run the following command with the same run ID, then stop and delete only the dedicated VM.

```sh
python3 tests/upgrade/rehearse.py clean --socket "$AVA_E1_SOCKET" --daemon-id "$AVA_E1_DAEMON_ID" --prefix "$run" --evidence "$evidence"
limactl stop ava-e1
limactl delete ava-e1
```

# Local Asterisk diagnostic fixture

This fixture builds Asterisk 20.20.1 from a checksum-pinned public release. Its synthetic FreePBX-style include files reproduce the measured custom file identities and modes. Docker disables networking and exposes no ports. A disposable diagnostic process shares only the PBX container’s isolated network namespace. The runner sends an explicit set of Python source files on stdin and mounts no workstation files or Docker socket.

From the repository root, select a dedicated disposable local Unix daemon and set its independently verified engine ID. Build the three images on it, then run the cases with the repository's Python test dependencies and Docker Compose installed.

```sh
export AVA_H1_DOCKER_HOST=unix:///path/to/disposable/docker.sock
export AVA_H1_DAEMON_ID=your-verified-engine-id
docker --host "$AVA_H1_DOCKER_HOST" build -t ava-h1-asterisk:20.20.1 tests/pbx_e2e
docker --host "$AVA_H1_DOCKER_HOST" build -f tests/pbx_e2e/probe.Dockerfile -t ava-h1-probe:local tests/pbx_e2e
docker --host "$AVA_H1_DOCKER_HOST" build -f tests/pbx_e2e/helper.Dockerfile -t ava-h1-helper:local admin_ui/backend/pbx_helper
PYTHONPATH=admin_ui/backend:. python -m pytest -q tests/pbx_e2e
```

The slow cases boot both include layouts, check Asterisk version/identity and run synthetic Local channels. One far end echoes the marker; a second answers and remains silent. Both the configured G.711 µ-law RTP adapter and 16 kHz AudioSocket adapter run against actual Asterisk. The test checks that no active channel remains. Each test removes its own uniquely named Compose project and volumes. The builds remain on the selected daemon for subsequent runs.

The setup cases run the Admin transaction and production runtime adapter against disposable Asterisk files, CLI reloads and ARI. They verify the generated configuration, repeated application, simulated regeneration of the include file, actual media on the installed route, and byte-identical undo. The failure matrix injects one error or rejected proof at each of ten boundaries. A second layout verifies that a manually written context becomes visible only after its include is loaded.

The test substitutes the Docker launcher’s host bind sources with fixture-only named volumes, and uses a fixture ARI subscriber for the engine updater, session count and running settings check. The ARI probe goes directly to the fixed loopback endpoint within the fixture. The packaged updater, request signature and FreePBX Apply Config UI have separate validation gates.

The operator action case uses the packaged helper and two independent synthetic Local calls. It verifies that an idle dialplan accepts a reload request, an active call blocks another reload, a named queue interface can pause and resume, and ending the reviewed channel preserves the other call. A separate locally built helper image can be selected with `AVA_H1_HELPER_IMAGE`.

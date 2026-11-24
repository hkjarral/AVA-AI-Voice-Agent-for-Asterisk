# Local Asterisk diagnostic fixture

This fixture builds Asterisk 20.20.1 from a checksum-pinned public release. Its synthetic FreePBX-style include files reproduce the measured custom file identities and modes. Docker disables networking and exposes no ports. A disposable diagnostic process shares only the PBX container’s isolated network namespace. The runner sends an explicit set of Python source files on stdin and mounts no workstation files or Docker socket.

From the repository root, select a dedicated disposable local Unix daemon and set its independently verified engine ID. Build both images on it, then run the cases with the repository's Python test dependencies and Docker Compose installed.

```sh
export AVA_H1_DOCKER_HOST=unix:///path/to/disposable/docker.sock
export AVA_H1_DAEMON_ID=your-verified-engine-id
docker --host "$AVA_H1_DOCKER_HOST" build -t ava-h1-asterisk:20.20.1 tests/pbx_e2e
docker --host "$AVA_H1_DOCKER_HOST" build -f tests/pbx_e2e/probe.Dockerfile -t ava-h1-probe:local tests/pbx_e2e
PYTHONPATH=admin_ui/backend:. python -m pytest -q tests/pbx_e2e
```

The slow cases boot both include layouts, check Asterisk version/identity and run synthetic Local channels. One far end echoes the marker; a second answers and remains silent. Both the configured G.711 µ-law RTP adapter and 16 kHz AudioSocket adapter run against actual Asterisk. The test checks that no active channel remains. Each test removes its own uniquely named Compose project and volumes. The builds remain on the selected daemon for subsequent runs.

These cases exercise the engine diagnostic, not wizard apply, undo, recovery or FreePBX regeneration. Complete those gates on the same isolated fixture when the orchestrator is available.

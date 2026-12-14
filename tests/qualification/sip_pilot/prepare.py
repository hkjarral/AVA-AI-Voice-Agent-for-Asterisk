"""Create an ephemeral profile from the tracked hybrid fixture only."""

import os
import socket
import sys
from pathlib import Path

import yaml


def check_sandbox():
    if sys.platform != "linux":
        raise SystemExit("The isolated Asterisk fixture requires Linux")
    mounts = [line.split() for line in Path("/proc/mounts").read_text().splitlines()]
    if (
        os.geteuid() == 0
        or socket.if_nameindex() != [(1, "lo")]
        or Path.cwd() != Path("/app")
        or not Path("/.dockerenv").exists()
        or not any(parts[1:3] == ["/app", "tmpfs"] for parts in mounts)
        or any(parts[1].startswith("/app/") for parts in mounts)
    ):
        raise SystemExit("Requires an unprivileged, network-none container with disposable /app")


def prepare(transport):
    check_sandbox()
    if transport not in ("websocket", "audiosocket"):
        raise SystemExit("Unsupported transport")
    for path in ("logs", "data", "pbx"):
        Path(path).mkdir()
    for source in Path(__file__).with_name("conf").glob("*.conf"):
        (Path("pbx") / source.name).write_bytes(source.read_bytes())
    Path("pbx/documentation").symlink_to("/tmpdocs")
    c = yaml.safe_load(Path("config/ai-agent.golden-local-hybrid.yaml").read_text())
    c["audio_transport"] = transport
    c["downstream_mode"] = "stream"
    c["barge_in"]["pipeline_talk_detect_enabled"] = True
    c["contexts"] = {
        "default": {
            "provider": "local_hybrid",
            "prompt": "Use the test reply.",
            "greeting": "Welcome to the orange garden. How can I help you today?",
            "profile": "wideband_pcm_16k",
            "tools": [],
        }
    }
    c["providers"]["openai_llm"]["chat_base_url"] = "http://127.0.0.1:18442/v1"
    opts = c["pipelines"]["local_hybrid"]["options"]
    opts["llm"]["base_url"] = "http://127.0.0.1:18442/v1"
    opts["llm"]["chat_base_url"] = opts["llm"]["base_url"]
    opts["stt"]["streaming"] = True
    c["profiles"]["wideband_pcm_16k"] = dict(
        output_resampler="linear",
        talk_detect_talking_threshold=1000,
        chunk_ms="auto",
        idle_cutoff_ms=1200,
        internal_rate_hz=16000,
        provider_pref=dict(
            input_encoding="linear16",
            input_sample_rate_hz=16000,
            output_encoding="linear16",
            output_sample_rate_hz=16000,
        ),
        transport_out=dict(encoding="slin16", sample_rate_hz=16000),
    )
    c["streaming"]["sample_rate"] = 16000
    opts["tts"]["format"] = dict(encoding="linear16", sample_rate=16000)
    c["audiosocket"].update(format="slin16", host="127.0.0.1", advertise_host="127.0.0.1")
    c["websocket_media"] = dict(
        connection_mode="asterisk_outbound",
        connection_name="aava_media",
        bind_host="127.0.0.1",
        advertise_host="127.0.0.1",
        port=8787,
        path="/media",
        format_policy="profile",
        fallback_format="ulaw",
        control_format="json",
        direction="both",
        allowed_remote_hosts=["127.0.0.1"],
        auth=dict(required=True, username="aava_media", password_env="ASTERISK_MEDIA_WS_PASSWORD"),
        tls=dict(enabled=False),
    )
    with Path("config/ai-agent.yaml").open("x") as output:
        yaml.safe_dump(c, output)


if __name__ == "__main__":
    prepare(sys.argv[1])

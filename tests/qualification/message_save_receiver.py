#!/usr/bin/env python3
"""Reference message-save receiver for #996 tests and qualification only (stdlib, loopback by default).

Two modes cover the contract's two receiver classes (contract v1, sections 4 and 8):

- ``dedup``: a stable ``receiver_key`` always maps to the same result. Repeating a send with the
  same key and body returns the stored result without a second save; the same key with a different
  body is refused with 409 (content can never mutate an existing key). ``GET /messages/<key>`` is
  the read-only lookup. Every reply states ``status`` explicitly: ``saved`` (durable business save)
  or ``accepted`` (taken in, saving not confirmed) when started with ``--ack accepted``.
- ``nonidempotent``: every POST saves a new record, keys are ignored and lookup is unsupported
  (501). With ``--drop-responses N`` the first N sends are applied and then the connection is closed
  without a reply, so the sender cannot know the outcome: the ``uncertain`` path.

``GET /_records`` returns the applied records so a test can count real side effects. This is not
a production receiver: no auth, in-memory only.

Usage:
    python3 tests/qualification/message_save_receiver.py --mode dedup --port 18996
"""

from __future__ import annotations

import argparse
import hashlib
import json
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 64 * 1024
MAX_KEY = 128


class ReceiverState:
    def __init__(self, mode, ack="saved", drop_responses=0):
        if mode not in ("dedup", "nonidempotent") or ack not in ("saved", "accepted"):
            raise ValueError("mode must be dedup|nonidempotent and ack saved|accepted")
        self.mode, self.ack, self.drop_responses = mode, ack, drop_responses
        self.records = []  # applied side effects, in order
        self.by_key = {}  # dedup: receiver_key -> (body hash, result)
        self.lock = threading.Lock()

    def send(self, body):
        """Apply one send. Returns (http_status, result, drop_reply)."""
        key = body.get("receiver_key")
        message = body.get("message")
        if not isinstance(message, dict):
            return 400, {"status": "rejected", "reason": "message_required"}, False
        if self.mode == "dedup" and not (isinstance(key, str) and 0 < len(key) <= MAX_KEY):
            return 400, {"status": "rejected", "reason": "receiver_key_required"}, False
        digest = hashlib.sha256(json.dumps(message, sort_keys=True).encode()).hexdigest()
        with self.lock:
            if self.mode == "dedup" and key in self.by_key:
                stored_digest, result = self.by_key[key]
                if stored_digest != digest:
                    return 409, {"status": "rejected", "reason": "receiver_key_conflict"}, False
                drop = self._take_drop()
                return 200, {**result, "duplicate": True}, drop
            ref = f"msg-{len(self.records) + 1:04d}"
            result = {"status": self.ack, "receiver_ref": ref}
            if self.mode == "dedup":
                result["receiver_key"] = key
                self.by_key[key] = (digest, result)
            self.records.append({"receiver_ref": ref, "receiver_key": key, "message": message})
            return (200 if self.ack == "saved" else 202), {**result, "duplicate": False}, self._take_drop()

    def lookup(self, key):
        if self.mode != "dedup":
            return 501, {"status": "lookup_unsupported"}
        with self.lock:
            entry = self.by_key.get(key)
        return (200, entry[1]) if entry else (404, {"status": "unknown"})

    def _take_drop(self):
        if self.drop_responses > 0:
            self.drop_responses -= 1
            return True
        return False


class _Handler(BaseHTTPRequestHandler):
    server_version = "MessageSaveReceiver/1"

    def log_message(self, *args):  # keep test output and qualification logs free of message bodies
        pass

    def _reply(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path != "/messages":
            return self._reply(404, {"status": "not_found"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._reply(400, {"status": "rejected", "reason": "body_size"})
        if length <= 0 or length > MAX_BODY:
            return self._reply(413 if length > MAX_BODY else 400, {"status": "rejected", "reason": "body_size"})
        try:
            body = json.loads(self.rfile.read(length))
        except ValueError:
            return self._reply(400, {"status": "rejected", "reason": "invalid_json"})
        if not isinstance(body, dict):
            return self._reply(400, {"status": "rejected", "reason": "invalid_json"})
        status, result, drop = self.server.state.send(body)
        if drop:
            # Applied, but the sender never hears back.
            self.close_connection = True
            return
        self._reply(status, result)

    def do_GET(self):
        state = self.server.state
        if self.path == "/_records":
            with state.lock:
                return self._reply(200, {"records": list(state.records)})
        if self.path.startswith("/messages/"):
            return self._reply(*state.lookup(urllib.parse.unquote(self.path[len("/messages/"):])))
        self._reply(404, {"status": "not_found"})


def make_server(mode, *, ack="saved", drop_responses=0, host="127.0.0.1", port=0):
    server = ThreadingHTTPServer((host, port), _Handler)
    server.daemon_threads = True
    server.state = ReceiverState(mode, ack, drop_responses)
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description="Reference #996 message-save receiver (tests/qualification only)")
    parser.add_argument("--mode", choices=["dedup", "nonidempotent"], required=True)
    parser.add_argument("--ack", choices=["saved", "accepted"], default="saved")
    parser.add_argument("--drop-responses", type=int, default=0)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18996)
    args = parser.parse_args(argv)
    server = make_server(args.mode, ack=args.ack, drop_responses=args.drop_responses, host=args.host, port=args.port)
    print(f"message-save receiver mode={args.mode} ack={args.ack} on {args.host}:{server.server_address[1]}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()

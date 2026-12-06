"""The installed default FastAPI telemetry must serve an actual HTTP request."""
import json
import socket
import threading
import time
import urllib.error
import urllib.request

from fastapi import FastAPI
import uvicorn


def test_default_telemetry_dependency_serves_http():
    app = FastAPI()

    @app.get('/health')
    def health():
        return {'status': 'ok'}

    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, log_level='error'))
    worker = threading.Thread(target=server.run, kwargs={'sockets': [listener]}, daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and worker.is_alive() and time.monotonic() < deadline:
            time.sleep(.01)
        assert server.started, 'local fixture server did not start'
        try:
            response = urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=5)
        except urllib.error.HTTPError as error:
            response = error
        assert response.status == 200, response.read().decode()
        assert json.load(response) == {'status': 'ok'}
    finally:
        server.should_exit = True
        worker.join(timeout=5)
        listener.close()
        assert not worker.is_alive(), 'local fixture server did not stop'


if __name__ == '__main__':
    test_default_telemetry_dependency_serves_http()
    print('default telemetry actual HTTP: 200')

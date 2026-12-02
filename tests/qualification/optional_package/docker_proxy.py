"""A deny-by-default Docker safety proxy for the synthetic rig, never product code."""
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import socket


class Denied(ValueError):
    pass


def allowed(method, path):
    match = re.fullmatch(r'(?:/v[0-9]+\.[0-9]+)?/containers/(admin_ui|ai_engine|local_ai_server|[a-f0-9]{64})/(json|restart)(\?t=(?:[0-9]|[1-5][0-9]|60))?', path)
    if not match:
        raise Denied()
    identifier, operation, query = match.groups()
    if (method, operation) not in {('GET', 'json'), ('POST', 'restart')} or (query and operation != 'restart'):
        raise Denied()
    return identifier, operation, query or ''


def owned(row, project, service):
    labels = row.get('Config', {}).get('Labels', {}) or {}
    if (labels.get('com.docker.compose.project') != project
            or labels.get('com.docker.compose.service') != service
            or not re.fullmatch('[a-f0-9]{64}', row.get('Id', ''))):
        raise Denied()
    return row['Id']


class UnixHTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(15)
        self.sock.connect('/var/run/docker.sock')


def daemon(method, path):
    connection = UnixHTTP('localhost', timeout=15)
    try:
        connection.request(method, path, body=b'')
        response = connection.getresponse()
        return response.status, response.read(4 * 1024 * 1024)
    finally:
        connection.close()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def log_message(self, *args):
        pass

    def dispatch(self):
        try:
            if self.command == 'GET' and self.path in ('/version', '/_ping'):
                status, body = daemon('GET', self.path)
            else:
                identifier, operation, query = allowed(self.command, self.path)
                project = os.environ['QUALIFICATION_PROJECT']
                name = project + '-' + identifier + '-1' if len(identifier) != 64 else identifier
                status, raw = daemon('GET', '/containers/' + name + '/json')
                if status != 200:
                    raise Denied()
                row = json.loads(raw)
                service = (row.get('Config', {}).get('Labels', {}) or {}).get('com.docker.compose.service')
                if service not in {'admin_ui', 'ai_engine', 'local_ai_server'}:
                    raise Denied()
                target = owned(row, project, service)
                if len(identifier) != 64 and service != identifier:
                    raise Denied()
                if operation == 'restart':
                    # Reinspect at the mutation boundary; never reuse cached ownership.
                    status, fresh = daemon('GET', '/containers/' + target + '/json')
                    if status != 200 or owned(json.loads(fresh), project, service) != target:
                        raise Denied()
                    status, body = daemon('POST', '/containers/' + target + '/restart' + query)
                else:
                    status, body = 200, raw
        except (Denied, ValueError, OSError, KeyError):
            status, body = 403, b'{"message":"qualification scope denied"}'
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == '__main__':
    ThreadingHTTPServer(('0.0.0.0', 2375), Handler).serve_forever()

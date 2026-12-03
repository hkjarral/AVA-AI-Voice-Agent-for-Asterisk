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


def daemon(method, path, headers=None):
    connection = UnixHTTP('localhost', timeout=15)
    try:
        connection.request(method, path, body=b'')
        response = connection.getresponse()
        body = response.read(4 * 1024 * 1024)
        if headers is not None:
            headers.update({k: v for k, v in response.getheaders() if k.lower() == 'x-docker-container-path-stat'})
        return response.status, body
    finally:
        connection.close()


STATUS_FILE = '/tmp/ava-bot-status.json'


def status_reader(path, project, headers):
    """Read-only GETs of Admin's local package-status reader, scoped to this project.

    Production Admin holds the Docker socket; this rig keeps the deny-by-default
    proxy and admits only: Admin's own container lookup, the exact project/ava_bot
    listing, that container's inspect, and an archive of the one fixed status file.
    """
    from urllib.parse import parse_qs, urlsplit
    url = urlsplit(path)
    route = re.sub(r'^/v[0-9]+\.[0-9]+', '', url.path)
    query = parse_qs(url.query)
    if route == '/containers/json':
        filters = json.loads(query.get('filters', ['{}'])[0])
        if set(filters) != {'label'} or sorted(filters['label']) != sorted(
                ['com.docker.compose.project=' + project, 'com.docker.compose.service=ava_bot']):
            raise Denied()
        return daemon('GET', path)
    match = re.fullmatch(r'/containers/([a-f0-9]{12}|[a-f0-9]{64})/(json|archive)', route)
    if not match:
        raise Denied()
    identifier, operation = match.groups()
    status, raw = daemon('GET', '/containers/' + identifier + '/json')
    if status != 200:
        raise Denied()
    labels = (json.loads(raw).get('Config', {}).get('Labels', {}) or {})
    if labels.get('com.docker.compose.project') != project:
        raise Denied()
    if operation == 'json':
        if set(query):
            raise Denied()
        return 200, raw
    if labels.get('com.docker.compose.service') != 'ava_bot' or query != {'path': [STATUS_FILE]}:
        raise Denied()
    return daemon('GET', path, headers)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.dispatch()

    def do_POST(self):
        self.dispatch()

    def log_message(self, *args):
        pass

    @staticmethod
    def _absent(path):
        match = re.fullmatch(r'(?:/v[0-9]+\.[0-9]+)?/containers/([A-Za-z0-9][A-Za-z0-9_.-]{0,127})/json', path)
        if not match or match.group(1) in ('admin_ui', 'ai_engine', 'local_ai_server') or re.fullmatch('[a-f0-9]{12}|[a-f0-9]{64}', match.group(1)):
            return None
        return match.group(1) if daemon('GET', '/containers/' + match.group(1) + '/json')[0] == 404 else None

    @staticmethod
    def _package(path):
        identifier = path.rsplit('/', 2)[-2]
        status, raw = daemon('GET', '/containers/' + identifier + '/json')
        labels = (json.loads(raw).get('Config', {}).get('Labels', {}) or {}) if status == 200 else {}
        return labels.get('com.docker.compose.service') == 'ava_bot'

    def dispatch(self):
        extra = {}
        try:
            if self.command == 'GET' and self.path in ('/version', '/_ping'):
                status, body = daemon('GET', self.path)
            elif self.command == 'GET' and re.fullmatch(r'(?:/v[0-9]+\.[0-9]+)?/containers/' + re.escape(
                    os.environ['QUALIFICATION_PROJECT'] + '-admin-ui') + '/json', self.path):
                # Admin's configured own-container lookup (AAVA_ADMIN_UI_CONTAINER_NAME): read-only, label-checked.
                status, body = daemon('GET', '/containers/' + os.environ['QUALIFICATION_PROJECT'] + '-admin-ui/json')
                labels = (json.loads(body).get('Config', {}).get('Labels', {}) or {}) if status == 200 else {}
                if (labels.get('com.docker.compose.project') != os.environ['QUALIFICATION_PROJECT']
                        or labels.get('com.docker.compose.service') != 'admin_ui'):
                    raise Denied()
            elif self.command == 'GET' and self._absent(self.path):
                # A name no container has: answer as the daemon does (404 NotFound), revealing nothing.
                # Admin's host-network HOSTNAME lookup is such a name; a 403 here is not daemon behaviour.
                status, body = 404, json.dumps({'message': 'No such container: ' + self._absent(self.path)}).encode()
            elif self.command == 'GET' and not re.fullmatch(r'(?:/v[0-9]+\.[0-9]+)?/containers/(admin_ui|ai_engine|local_ai_server)/json', self.path) and (
                    re.search(r'/containers/json\?', self.path) or re.search(r'/archive\?', self.path)
                    or re.fullmatch(r'(?:/v[0-9]+\.[0-9]+)?/containers/[a-f0-9]{12}/json', self.path)
                    or (re.fullmatch(r'(?:/v[0-9]+\.[0-9]+)?/containers/[a-f0-9]{64}/json', self.path) and self._package(self.path))):
                status, body = status_reader(self.path, os.environ['QUALIFICATION_PROJECT'], extra)
            else:
                identifier, operation, query = allowed(self.command, self.path)
                project = os.environ['QUALIFICATION_PROJECT']
                # The rig names Admin explicitly (container_name <project>-admin-ui); other services keep Compose names.
                name = (project + '-admin-ui' if identifier == 'admin_ui' else project + '-' + identifier + '-1') if len(identifier) != 64 else identifier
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
        for key, value in extra.items():
            self.send_header(key, value)
        self.send_header('Content-Type', 'application/x-tar' if extra else 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == '__main__':
    ThreadingHTTPServer(('0.0.0.0', 2375), Handler).serve_forever()

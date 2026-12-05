"""Closed, bounded public projection of non-authoritative storage observations."""
import json


def project(measured):
    """Never expose helper internals or turn display evidence into admission."""
    try:
        if not isinstance(measured, dict):
            return None
        source = measured['capacity']
        if not isinstance(source, dict):
            return None

        def amount(value):
            if type(value) is not int or not 0 <= value < 2**63:
                raise ValueError
            return value

        def text(value, maximum):
            if (not isinstance(value, str)
                    or not 0 < len(value.encode('utf-8')) <= maximum
                    or any(ord(char) < 32 or ord(char) == 127 for char in value)):
                raise ValueError
            return value

        components = source['components']
        filesystems = source['filesystems']
        if (not isinstance(components, list) or not 1 <= len(components) <= 4
                or not isinstance(filesystems, list) or not 1 <= len(filesystems) <= 8):
            raise ValueError
        rows = []
        names = set()
        for row in components:
            name = row['name']
            if (name not in ('build_headroom', 'ai_engine', 'admin_ui', 'local_ai_server')
                    or name in names):
                raise ValueError
            names.add(name)
            rows.append(dict(name=name, bytes=amount(row['bytes'])))

        mounts = []
        for row in filesystems:
            if row['kind'] not in ('docker', 'project', 'containerd'):
                raise ValueError
            mounts.append(dict(
                kind=row['kind'], mount_point=text(row['mount_point'], 1024),
                **{key: amount(row[key]) for key in
                   ('available_bytes', 'required_bytes', 'backup_bytes')},
            ))
        if type(source['external_verified']) is not bool:
            raise ValueError
        capacity = dict(
            components=rows, filesystems=mounts,
            external_verified=source['external_verified'],
            **{key: amount(source[key]) for key in
               ('build_required_bytes', 'backup_required_bytes')},
        )
        if 'allowance_scope' in source:
            capacity['allowance_scope'] = text(source['allowance_scope'], 256)
        warnings = measured.get('warnings', [])
        if not isinstance(warnings, list) or len(warnings) > 4:
            raise ValueError
        result = dict(capacity=capacity, warnings=[text(value, 2048) for value in warnings])
        if len(json.dumps(result, allow_nan=False).encode()) > 16384:
            raise ValueError
        return result
    except (KeyError, TypeError, ValueError, UnicodeError):
        return None

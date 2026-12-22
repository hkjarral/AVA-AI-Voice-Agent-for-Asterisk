"""Read-only, fail-closed pre-tag CodeQL gate. Never print API errors or findings."""
import argparse
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

REPO = 'hkjarral/AVA-AI-Voice-Agent-for-Asterisk'


def api(path, paginated=False):
    args = ['gh', 'api', '-H', 'Accept: application/vnd.github+json', f'repos/{REPO}/{path}']
    if paginated:
        args += ['--paginate', '--slurp']
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if result.returncode:
        raise ValueError('GitHub read failed; verify access privately')
    value = json.loads(result.stdout)
    if paginated:
        if not isinstance(value, list) or any(not isinstance(page, list) for page in value):
            raise ValueError('Invalid paginated response')
        return [item for page in value for item in page]
    return value


def evaluate(sha, analyses, alerts, acceptance, release):
    if not re.fullmatch(r'[0-9a-f]{40}', sha):
        raise ValueError('Invalid release SHA')
    scans = {}
    for row in analyses:
        if row['tool']['name'] != 'CodeQL':
            continue
        if row['ref'] != 'refs/heads/main':
            raise ValueError('Unexpected analysis ref')
        category = row.get('category') or row.get('analysis_key')
        if not isinstance(category, str) or not category:
            raise ValueError('Missing analysis identity')
        if category not in scans or row['id'] > scans[category]['id']:
            scans[category] = row
    if '/language:python' not in scans:
        raise ValueError('Required main Python CodeQL analysis missing')
    for row in scans.values():
        if row['commit_sha'] != sha or row.get('error') != '' or type(row.get('results_count')) is not int or row['results_count'] < 0:
            raise ValueError('CodeQL analysis stale, incomplete or failed')
    outstanding = set()
    for row in alerts:
        if row['tool']['name'] != 'CodeQL':
            continue
        if row['state'] != 'open':
            raise ValueError('Unexpected alert state')
        rule = row['rule']
        if 'security_severity_level' not in rule:
            raise ValueError('Missing severity')
        severity = rule['security_severity_level']
        if severity not in (None, 'low', 'medium', 'high', 'critical'):
            raise ValueError('Unknown severity')
        if severity in ('high', 'critical'):
            number = row['number']
            if type(number) is not int or number <= 0:
                raise ValueError('Invalid alert identity')
            outstanding.add(number)
    accepted = set()
    if acceptance is not None:
        if acceptance['release'] != release or acceptance['sha'] != sha:
            raise ValueError('Acceptance does not match release revision')
        for item in acceptance['acceptances']:
            if (type(item['number']) is not int or item['number'] in accepted
                    or not isinstance(item['reason'], str) or not item['reason'].strip()
                    or not isinstance(item['maintainer'], str) or not item['maintainer'].strip()):
                raise ValueError('Invalid explicit acceptance')
            accepted.add(item['number'])
        if accepted - outstanding:
            raise ValueError('Acceptance includes items outside current open findings')
    remaining = sorted(outstanding - accepted)
    if remaining:
        raise ValueError('Unaccepted CodeQL high/critical alert numbers: ' + ', '.join(map(str, remaining)))
    return len(outstanding)


def private_acceptance(path):
    # Reject symlinks and group/world-readable files before reading private reasons.
    if Path(path).resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError('Acceptance file must be outside the repository')
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd) as source:
        mode = os.fstat(source.fileno())
        if not stat.S_ISREG(mode.st_mode) or mode.st_uid != os.getuid() or mode.st_mode & 0o077:
            raise ValueError('Acceptance file must be owner-only and owned by current user')
        return json.load(source)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--sha', required=True)
    parser.add_argument('--release', required=True)
    parser.add_argument('--acceptance-file', type=Path)
    args = parser.parse_args()
    try:
        if api('commits/main')['sha'] != args.sha:
            raise ValueError('Release revision must match current main')
        analyses = api('code-scanning/analyses?ref=refs/heads/main&tool_name=CodeQL&per_page=100', True)
        alerts = api('code-scanning/alerts?state=open&ref=refs/heads/main&tool_name=CodeQL&per_page=100', True)
        accepted = private_acceptance(args.acceptance_file) if args.acceptance_file else None
        count = evaluate(args.sha, analyses, alerts, accepted, args.release)
        if api('commits/main')['sha'] != args.sha:
            raise ValueError('Main advanced during gate; rerun')
    except ValueError as exc:
        # Only locally authored messages are safe; JSON exceptions may quote data.
        message = str(exc) if type(exc) is ValueError else 'Invalid private or API JSON'
        print('BLOCKED: ' + message, file=sys.stderr)
        return 1
    except Exception:
        print('BLOCKED: unable to validate complete release security evidence', file=sys.stderr)
        return 1
    print(f'PASS: current main CodeQL gate; {count} explicitly accepted high/critical findings')
    return 0


if __name__ == '__main__':
    sys.exit(main())

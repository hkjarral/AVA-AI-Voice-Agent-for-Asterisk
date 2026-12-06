"""Advisory first-start checklist; never part of the engine or call admission."""
import os
from services import ui_preferences

KEY = 'upgrade_8_checked'
ITEMS = [
    {'label': 'Server and storage', 'href': '/updates'},
    {'label': 'Installation access', 'href': '/updates'},
    {'label': 'People and sign-in', 'href': '/users'},
    {'label': 'Agents and settings', 'href': '/agents'},
    {'label': 'Active calls', 'href': '/history'},
    {'label': 'Backup', 'href': '/yaml'},
    {'label': 'AVA 8.0 release', 'href': '/updates'},
]

def running_version():
    from src import __version__
    return __version__

def prepared_transition(root):
    from services import upgrade_prep_gate as gate
    # Historical record validation uses its creation time. Expiration or legitimate
    # 8.0 migrations do not invalidate an already completed, reviewed transition.
    record, _ = gate.current_record(root, None, gate.now())
    if not record:
        return False
    binding = record['binding']
    if not str(gate.source_version(root, binding['target_commit'])).startswith('8.'):
        return False
    version = gate.source_version(root, binding['source_commit'])
    parts = tuple(int(part) for part in version.split('.'))
    if not (parts[0] == 7 and parts >= (7, 7, 7)):
        return False
    for job in gate.record_jobs(root, record['record_id']):
        if (job.get('status') == 'success' and job.get('type', 'update') == 'update'
                and job.get('prep_request_id') == record['request_id']
                and job.get('source_commit') == binding['source_commit']
                and job.get('target_commit') == binding['target_commit']
                and job.get('resolved_target_commit') == binding['target_commit']
                and job.get('preparation_generation') == gate.canonical('record').generation(binding)):
            return True
    return False

def read(principal):
    if not str(running_version()).startswith('8.'):
        return {'required': False}
    try:
        prepared = prepared_transition(os.getenv('PROJECT_ROOT', '/app/project'))
    except Exception:
        prepared = False
    if prepared:
        return {'required': False}
    prefs = ui_preferences.read(ui_preferences.owner(principal))
    if prefs.get(KEY) is True:
        return {'required': False, 'acknowledged': True}
    return {'required': True, 'title': 'You already updated straight to 8.0',
            'detail': 'AVA could not verify the 7.7.7 preparation for this upgrade. Calls keep working. Check these items now. Mark as checked records your acknowledgement; it does not repair settings or verify a phone call.',
            'items': ITEMS, 'help': 'https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/main/docs/UPGRADE_8.md'}

def acknowledge(principal):
    ui_preferences.update(ui_preferences.owner(principal), {KEY: True})
    return {'required': False, 'acknowledged': True}

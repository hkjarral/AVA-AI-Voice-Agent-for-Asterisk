"""Fixed operator guidance; helper output never supplies instructions."""
from pbx_helper.action_evidence import CHECKED_VERSION, DISPLAY_VERSION

STEPS = ('1. Open System → Asterisk. 2. Run Connection Check and ask your PBX administrator '
         'to fix the reported local access or compatibility problem. 3. Re-check, then request a new card.')


class InspectionUnavailable(ValueError):
    def __init__(self, reply=None):
        super().__init__('inspection_unavailable')
        self.reply = reply


def unavailable(reply=None):
    version = reply.get('observed_version') if isinstance(reply, dict) else None
    checked = (f' Checked on Asterisk {CHECKED_VERSION}; found {version}.'
               if isinstance(version, str) and DISPLAY_VERSION.fullmatch(version) else '')
    return ('AVA could not safely verify this call, device or the saved phone settings. '
            'Nothing was changed.' + checked + ' The action supports Asterisk 20 with verified responses only. ' + STEPS)

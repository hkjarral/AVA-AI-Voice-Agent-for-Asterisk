# SPDX-License-Identifier: Elastic-2.0
import pytest
from ava_bot.channels import action_result


def test_recorded_call_result_dto_accepts_only_known_bounded_fields():
    fields = [['Recorded outcome','completed'], ['Destination','+12025550123'],
              ['Approved update','Update'], ['Answered','Unknown'],
              ['Message spoken','Not verified'], ['AVA after greeting','No transcript recorded.']]
    body = dict(kind='action_result', fields=fields, buttons=[])
    assert action_result.decode(body).fields == tuple(map(tuple, fields))
    for extra in ([['Arbitrary','text']], [['Answered','Yes']]):
        with pytest.raises(ValueError):
            action_result.decode({**body, 'fields': fields + extra})
    with pytest.raises(ValueError):
        action_result.decode({**body,'buttons':[{'action':'call_again'}]})
    with pytest.raises(ValueError):
        action_result.decode({**body,'fields': [*fields[:4],['Message spoken','Delivered']]})


def test_old_action_status_and_expired_call_result_stay_supported():
    for fields in ([['Action','Save'],['Status','Done']],
                   [['Recorded outcome','completed'],['Privacy','Private call details expired after seven days.']]):
        assert action_result.decode(dict(kind='action_result', fields=fields, buttons=[]))

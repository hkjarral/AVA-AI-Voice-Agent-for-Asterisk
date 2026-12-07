# SPDX-License-Identifier: Elastic-2.0
"""Cancel is a distinct signed decision; the original approval proof stays first."""
import pytest
from ava_bot.runtime import _card, _decision_ref


def card():
    return {"kind":"action_review","fields":[["Action","Restart Admin"]],"buttons":[
        {"label":"Confirm","action":"confirm","item_id":"a"*32,"version":1,"hash":"b"*64},
        {"label":"Cancel","action":"cancel","item_id":"a"*32,"version":1,"hash":"b"*64}]}


def test_cancel_has_its_own_action_proof_and_original_staging_proof():
    decoded=_card(card())
    confirm,cancel=decoded.buttons
    assert _decision_ref(confirm.action,confirm.item_id,confirm.version,confirm.hash)["action"]=="confirm"
    assert _decision_ref(cancel.action,cancel.item_id,cancel.version,cancel.hash)["action"]=="cancel"


def test_cancel_cannot_bind_another_item_or_version():
    for field,value in (("item_id","c"*32),("version",2),("hash","d"*64),("action","confirm")):
        value_card=card();value_card["buttons"][1][field]=value
        with pytest.raises(ValueError):_card(value_card)

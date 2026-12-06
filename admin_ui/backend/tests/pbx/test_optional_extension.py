"""Loaded optional routes must be checked before preview, confirmation and publication."""
import pytest

from pbx_helper import ops
from services import pbx_setup as setup
from services.pbx_plan import PlanError
from services.principal import Principal

ADMIN = Principal("user", "operator-id", "fixture-admin", frozenset({"config.read"}), True)


@pytest.mark.asyncio
async def test_collision_refuses_preview_without_mutation(setup_runtime, monkeypatch):
    observed = []
    original = setup_runtime.helper

    async def helper(d, req, **kwargs):
        if req['op'] == 'check_extension':
            observed.append(req)
            return {'result': 'occupied'}
        return await original(d, req, **kwargs)

    monkeypatch.setattr(setup_runtime, 'helper', helper)
    with pytest.raises((setup.Refused, PlanError), match='extension'):
        await setup.preview(ADMIN, runtime=setup_runtime, test_extension={'number': '821', 'agent': 'desk'})
    assert observed == [{'op': 'check_extension', 'number': '821'}]
    assert not setup_runtime.actions


@pytest.mark.asyncio
async def test_new_collision_between_preview_and_confirm_refuses_before_write(setup_runtime, monkeypatch):
    observed = iter(['free', 'occupied'])
    original = setup_runtime.helper

    async def helper(d, req, **kwargs):
        if req['op'] == 'check_extension':
            return {'result': next(observed)}
        return await original(d, req, **kwargs)

    monkeypatch.setattr(setup_runtime, 'helper', helper)
    preview = await setup.preview(ADMIN, runtime=setup_runtime, test_extension={'number': '828', 'agent': 'desk'})
    assert '828,1,Goto(from-ai-agent-desk,s,1)' in preview.plan.targets[0].masked_preview
    run = await setup.apply(preview.plan_id, ADMIN, consent=True, runtime=setup_runtime)
    assert run.outcome == 'refused' and not setup_runtime.actions


@pytest.mark.parametrize('number', ['_8XX', '*88', '0@other', '2\n', '', 81, '1' * 17])
def test_lookup_has_one_fixed_context_and_numeric_input(number):
    with pytest.raises(ops.OperationError):
        ops._validate({'op': 'check_extension', 'number': number})
    assert ops._validate({'op': 'check_extension', 'number': '00083'}) == 'check_extension'


@pytest.mark.parametrize('root_entry', ["Alt. Switch => 'Realtime/fixture' [pbx_config]", "Include => 'from-internal-custom|12:00-13:00' [pbx_config]", "Include => 'from-internal' [pbx_config]", "Include => 'missing' [pbx_config]"])
def test_ambiguous_loaded_topology_cannot_prove_a_free_number(root_entry):
    from pbx_helper import ctl, extensions
    def rx(command, arg):
        if command == ctl.Command.EXTENSION_SHOW:
            return 'There is no existence of 083@from-internal extension'
        if arg == 'from-internal':
            return "[ Context 'from-internal' created by 'pbx_config' ]\n" + root_entry + '\n-= 0 extensions (0 priorities) in 1 context. =-'
        return "There is no existence of 'missing' context"
    assert extensions.check(rx, '083', b'', 'extensions_custom.conf') == {'result':'unknown'}


def test_foreign_copy_of_managed_line_is_occupied_even_if_destination_matches():
    from pbx_helper import blocks, ctl, extensions
    body = b'[from-internal-custom]\nexten => 093,1,Goto(from-ai-agent-desk,s,1)\n'
    current = blocks.apply_block(b'; original\n', body)
    def rx(command, arg):
        if command == ctl.Command.EXTENSION_SHOW:
            return "[ Included context 'from-internal-custom' created by 'pbx_config' ]\n'093' => 1. Goto(from-ai-agent-desk,s,1) [extensions_custom.conf:100]\n-= 1 extension (1 priority) in 1 context. =-"
        return f"[ Context '{arg}' created by 'pbx_config' ]\n" + ("Include => 'from-internal-custom' [pbx_config]\n" if arg == 'from-internal' else '') + '-= 0 extensions (0 priorities) in 1 context. =-'
    assert extensions.check(rx, '093', current, 'extensions_custom.conf') == {'result':'occupied'}


def test_loaded_app_proof_keeps_all_arguments():
    expected = setup._expected("[from-internal-custom]\nexten => 099,1,Goto(from-ai-agent-desk,s,1)\n")
    assert expected == {"from-internal-custom": ["Goto(from-ai-agent-desk,s,1)"]}

import json
import pytest
from pydantic import ValidationError
from assistant.dispatcher import call_tool
from .conftest import ADMIN, VIEWER

@pytest.mark.asyncio
async def test_recent_summaries_are_small_projected_real_store(site):
    result = await call_tool(ADMIN, 'ava_read', {'resource':'calls.recent_summaries','params':{'limit':2}})
    rows = result['data']['calls']
    assert [row['call_id'] for row in rows] == ['call-a', 'call-b']
    assert len(json.dumps(result).encode()) < 2000
    assert all(not set(row) & {'conversation_history','tool_calls','call_metadata','diagnostics_snapshot'} for row in rows)

@pytest.mark.asyncio
async def test_recent_summaries_exact_ids_and_viewer_privacy(site):
    result = await call_tool(VIEWER, 'ava_read', {'resource':'calls.recent_summaries','params':{'call_ids':['call-b']}})
    assert len(result['data']['calls']) == 1
    assert 'sk-fixture' not in json.dumps(result)
    assert '+120255501' not in json.dumps(result)

def test_recent_summaries_bounds():
    from catalog.adapters.calls import RecentSummaryParams
    for params in ({'limit':11}, {'limit':0}, {'call_ids':[]}, {'call_ids':['a']*11}, {'call_ids':['a'],'limit':2}):
        with pytest.raises(ValidationError):
            RecentSummaryParams.model_validate(params)


@pytest.mark.asyncio
async def test_bad_args_includes_valid_shape(site):
    from assistant.dispatcher import ToolError
    with pytest.raises(ToolError) as error:
        await call_tool(ADMIN, 'ava_read', {'resource':'calls.recent_summaries','params':{'last':2}})
    assert error.value.code == 'bad_args'
    assert error.value.valid_arguments['resource'] == 'calls.recent_summaries'
    assert 'limit' in error.value.valid_arguments['params_schema']['properties']


@pytest.mark.asyncio
async def test_source_and_envelope_caps_with_long_multibyte_rows(site):
    from api import calls as api
    from datetime import datetime, timezone
    from src.core.call_history import CallRecord
    store = api._get_call_history_store()
    for index in range(10):
        record = CallRecord(call_id='f'*150+str(index), start_time=datetime.now(timezone.utc),
                            end_time=datetime.now(timezone.utc), duration_seconds=30,
                            context_name='漢'*10000, provider_name='漢'*10000, outcome='漢'*10000,
                            conversation_history=[{'content':'RAW BLOB'*10000}])
        assert await store.save(record)
    result = await call_tool(ADMIN, 'ava_read', {'resource':'calls.recent_summaries','params':{'limit':10}})
    wire = json.dumps({'result':result,'sensitive':False,'taint_added':False},ensure_ascii=False,separators=(',',':'))
    assert len(wire.encode()) <= 7600
    assert len(result['data']['calls']) == 10
    for row in result['data']['calls']:
        assert len(json.dumps(row,ensure_ascii=False,separators=(',',':')).encode()) <= 768
    assert 'RAW BLOB' not in wire
    two = await call_tool(ADMIN, 'ava_read', {'resource':'calls.recent_summaries','params':{'limit':2}})
    assert len(json.dumps(two,ensure_ascii=False)) < 2000

@pytest.mark.asyncio
@pytest.mark.parametrize('reference', ['12025550143', 'caller phone prose', 'sk-fixturecanary0123456789abcdefABCDEF'])
async def test_recent_summaries_projects_untrusted_call_references(site, reference):
    from api import calls as api
    from datetime import datetime, timezone
    from src.core.call_history import CallRecord
    store = api._get_call_history_store()
    assert await store.save(CallRecord(call_id=reference, start_time=datetime.now(timezone.utc),
                                      end_time=datetime.now(timezone.utc), duration_seconds=30))
    result = await call_tool(VIEWER, 'ava_read', {'resource':'calls.recent_summaries','params':{'limit':1}})
    assert result['data']['calls'][0]['call_id'] == 'unknown'
    assert reference not in json.dumps(result)

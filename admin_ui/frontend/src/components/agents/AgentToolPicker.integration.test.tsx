// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { useState } from 'react';
import axios from 'axios';
import { beforeEach, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import AgentToolPicker from './AgentToolPicker';
import { parseAgentConfig, serializeAgentConfig } from './agentToolConfig';
import { inactivityFallbackDestinations } from './agentToolInventory';
vi.mock('axios');
const destinations = [
    {key:'menu',type:'dialplan',target:'s',description:'Menu',completionAllowed:true},
    {key:'survey',type:'dialplan',target:'s',description:'Survey',completionAllowed:true,requiresOptIn:true},
    {key:'private',type:'dialplan',target:'s',description:'Private',completionAllowed:true},
];
const original = {search_knowledge:{folders:['Desk']},future_tool:{deny:['private']},transfer:{destination_policy:'selected',destination_keys:['menu','survey']}};
function Harness({opaque=false, disabled=false}: {opaque?:boolean;disabled?:boolean}) {
    const [state,setState] = useState(parseAgentConfig({tool_configs_json:JSON.stringify(opaque ? {__ava_stored_json__:'«secret:signed-fixture»'} : original)}));
    return <><AgentToolPicker catalog={[]} catalogError={false} state={state} onChange={setState}
        transferDestinations={destinations.map(item=>({...item,completionAllowed:!disabled}))}
        googleCalendars={[]} microsoftAccounts={[]} voicemailMailboxes={[]}/>
        <output data-testid="saved">{serializeAgentConfig(state).tool_configs_json}</output></>;
}
beforeEach(()=>{vi.mocked(axios.get).mockResolvedValue({data:{folders:['Desk','Public']}});});
it('saves scoped dialplan completion and knowledge together, preserving unknown policies on reopen', async()=>{
    render(<Harness/>);
    await screen.findByRole('checkbox',{name:'Public'});
    fireEvent.change(screen.getByLabelText('Agent completion destinations'),{target:{value:'selected'}});
    fireEvent.click(screen.getByRole('checkbox',{name:'survey · caller opt-in required'}));
    expect(screen.queryByRole('checkbox',{name:'private'})).not.toBeInTheDocument();
    expect(screen.queryByRole('option',{name:'Hand off to survey'})).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('checkbox',{name:'Desk'}));
    fireEvent.click(screen.getByRole('checkbox',{name:'Public'}));
    const saved=JSON.parse(screen.getByTestId('saved').textContent!);
    expect(saved).toEqual({...original,search_knowledge:{folders:['Public']},hangup_call:{destination_keys:['survey']}});
    expect(JSON.parse(serializeAgentConfig(parseAgentConfig({tool_configs_json:JSON.stringify(saved)})).tool_configs_json!)).toEqual(saved);
    expect(inactivityFallbackDestinations(destinations,'inherit',[])).toEqual([]);
});
it('keeps opaque policy inaccessible and unchanged',async()=>{
    render(<Harness opaque/>);
    expect(screen.queryByLabelText('Agent completion destinations')).not.toBeInTheDocument();
    const folders=await screen.findByRole('group',{name:'Knowledge folders'});
    for(const box of within(folders).getAllByRole('checkbox')) expect(box).toBeDisabled();
    expect(JSON.parse(screen.getByTestId('saved').textContent!)).toEqual({__ava_stored_json__:'«secret:signed-fixture»'});
});
it('offers no completion routes when global tools disable them',()=>{
    render(<Harness disabled/>);
    fireEvent.change(screen.getByLabelText('Agent completion destinations'),{target:{value:'selected'}});
    expect(within(screen.getByRole('region',{name:'Agent conversation completion'})).queryByRole('checkbox',{name:/survey/})).not.toBeInTheDocument();
    expect(screen.queryByRole('option',{name:'Hand off to menu'})).not.toBeInTheDocument();
});

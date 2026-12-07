// @vitest-environment jsdom
import {fireEvent, render, screen, waitFor} from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import {beforeEach, describe, expect, it, vi} from 'vitest';
import {MemoryRouter} from 'react-router-dom';
import yaml from 'js-yaml';
import VADPage from './VADPage';
const state = vi.hoisted(() => ({
 config: {} as Record<string, unknown>, post: vi.fn(),
 resolved: {transport: 'audiosocket', vad_mode: 'auto', vad_resolved: [{engine:'voice', kind:'full_agent', resolves_to:'local_vad'}], barge_in_resolved:[{engine:'voice',kind:'full_agent',handling:'provider_with_engine_fallback',fallback_after_ms:250 as number|null},{engine:'native',kind:'full_agent',handling:'provider',fallback_after_ms:null},{engine:'modular',kind:'pipeline',handling:'engine',fallback_after_ms:null}], inactivity_overrides:{count:1,total_agents:2,agents:['sales']}},
}));
vi.mock('axios',()=>({default:{get:vi.fn(async()=>({data:state.resolved})),post:state.post}}));
vi.mock('../../hooks/useConfirmDialog',()=>({useConfirmDialog:()=>({confirm:vi.fn()})}));
vi.mock('../../hooks/useRestartRequired',()=>({useRestartRequired:()=>({restartRequired:false,refetch:vi.fn()})}));
vi.mock('../../utils/configCache',()=>({getCachedConfig:()=>({config:state.config,yamlError:null}),loadConfigYaml:async()=>({config:state.config,yamlError:null})}));
beforeEach(()=>{vi.clearAllMocks();localStorage.clear();state.resolved.transport='audiosocket';state.config={audio_transport:'audiosocket',vad:{enhanced_enabled:true},barge_in:{enabled:true,min_ms:250},tools:{keep:true}};state.post.mockResolvedValue({data:{}});});
const open=()=>render(<MemoryRouter><VADPage/></MemoryRouter>);
describe('combined voice activity settings',()=>{
 it('renders saved resolved decisions and agent overrides without summary cards',async()=>{
  open();expect(await screen.findByRole('list',{name:'Auto resolves to'})).toHaveTextContent('voice (full agent)Local VAD');
  const grouped=screen.getByRole('list',{name:'How interruptions are handled'});
  expect(grouped).toHaveTextContent('voice (full agent)Provider, engine fallback after 250 ms');
  expect(grouped).toHaveTextContent('native (full agent)Provider handles interruptions');
  expect(grouped).toHaveTextContent('modular (pipeline)Engine barge-in with these settings');
  expect(screen.getByRole('table',{name:'How interruptions are handled per engine',hidden:true})).toHaveTextContent('Pipeline');
  expect(screen.getAllByText('Show per engine')).toHaveLength(2);
  expect(screen.getByText('Mode: Auto (per-provider)')).toBeInTheDocument();
  expect(grouped.parentElement!.querySelectorAll('button')).toHaveLength(0);
  expect(screen.getByText(/1 of 2 agents override them \(sales\)/)).toBeInTheDocument();
  expect(screen.getAllByRole('button',{name:'Save Changes'})).toHaveLength(1);
 });
 it('saves merged barge-in fields to the original YAML keys',async()=>{
  open();fireEvent.change(await screen.findByLabelText('Minimum Duration (ms)'),{target:{value:'310'}});
  fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
  await waitFor(()=>expect(state.post).toHaveBeenCalledOnce());
  const saved=yaml.load(state.post.mock.calls[0][1].content) as Record<string,unknown>;
  expect(saved.barge_in).toEqual({enabled:true,min_ms:310});expect(saved.tools).toEqual({keep:true});
 });
 it.each(['audiosocket','externalmedia','websocket'])('shows squelch only for AudioSocket with %s saved',async transport=>{
  state.resolved.transport=transport;state.config.audio_transport=transport;open();
  await screen.findByRole('list',{name:'Auto resolves to'});
  expect(Boolean(screen.queryByLabelText('Enable Upstream Squelch'))).toBe(transport==='audiosocket');
  if(transport!=='audiosocket')expect(screen.getByText(/Not in use: the audio transport is/)).toBeInTheDocument();
 });
 it('preserves expert read-only gating and advanced barge-in key updates in one save',async()=>{
  open();const minimum=await screen.findByLabelText('Min Utterance Duration (ms)');
  expect(minimum).toBeDisabled();
  fireEvent.click(screen.getByLabelText('Utterance Expert Settings'));
  expect(minimum).not.toBeDisabled();
  fireEvent.change(minimum,{target:{value:'900'}});
  fireEvent.change(screen.getByLabelText('Provider Fallback Providers'),{target:{value:'google_live, grok'}});
  fireEvent.change(screen.getByLabelText('Grok Fallback Min Duration (ms)'),{target:{value:'150'}});
  fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
  await waitFor(()=>expect(state.post).toHaveBeenCalledOnce());
  const saved=yaml.load(state.post.mock.calls[0][1].content) as {barge_in:unknown;vad:unknown};
  expect(saved.barge_in).toEqual({enabled:true,min_ms:250,provider_fallback_providers:['google_live','grok'],provider_fallback_min_ms_by_provider:{grok:150}});
  expect(saved.vad).toEqual({enhanced_enabled:true,min_utterance_duration_ms:900});
 });

});

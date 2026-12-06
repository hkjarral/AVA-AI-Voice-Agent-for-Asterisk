// @vitest-environment jsdom
import {fireEvent,render,screen} from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import {beforeEach,describe,expect,it,vi} from 'vitest';
import StreamingPage from './StreamingPage';
const state=vi.hoisted(()=>({config:{audio_transport:'externalmedia',streaming:{}}}));
vi.mock('axios',()=>({default:{get:vi.fn(async()=>({data:[]})),post:vi.fn()}}));
vi.mock('../../hooks/useRestartRequired',()=>({useRestartRequired:()=>({restartRequired:false,refetch:vi.fn()})}));
vi.mock('../../utils/configCache',()=>({getCachedConfig:()=>({config:state.config,yamlError:null}),loadConfigYaml:async()=>({config:state.config,yamlError:null})}));
beforeEach(()=>{state.config={audio_transport:'externalmedia',streaming:{}};});
describe('streaming form layout',()=>{
 it.each(['audiosocket','externalmedia','websocket'])('only exposes Greeting RTP wait on External Media (%s)',async transport=>{
  state.config.audio_transport=transport;render(<StreamingPage/>);await screen.findByLabelText('Downstream Mode');
  expect(Boolean(screen.queryByLabelText('Greeting RTP Wait (ms)'))).toBe(transport==='externalmedia');
  expect(screen.getByLabelText('Greeting Min Start (ms)')).toHaveAttribute('readonly');
 });
 it('updates sticky latency band and header using existing estimate logic',async()=>{
  render(<StreamingPage/>);const strip=await screen.findByRole('status',{name:'Estimated first-byte latency'});
  expect(strip).toHaveTextContent('Moderate');expect(strip.className).toContain('bg-yellow-500/10');
  fireEvent.change(screen.getByLabelText('Jitter Buffer (ms)'),{target:{value:'100'}});
  expect(strip).toHaveTextContent('Fast');expect(strip.className).toContain('bg-green-500/10');
  fireEvent.change(screen.getByLabelText('Jitter Buffer (ms)'),{target:{value:'3000'}});
  expect(strip).toHaveTextContent('Slow');expect(strip.className).toContain('bg-red-500/10');
  expect(document.querySelector('[data-readiness]')).toHaveTextContent('Estimated first-byte latency ~4.0 s · Slow');
  expect(strip).toHaveTextContent('Estimated first-byte latency ~4.0 s · Slow· updates as you change options');
  expect(strip.querySelectorAll('button')).toHaveLength(0);
 });
 it('names the Latency chip and draws each section as a bordered panel',async()=>{
  render(<StreamingPage/>);await screen.findByLabelText('Downstream Mode');
  const chips=screen.getByRole('navigation',{name:'Form sections'});
  expect(Array.from(chips.querySelectorAll('button')).map(b=>b.textContent)).toEqual(['Playback & stream','Greeting readiness','Normalizer & egress','Latency','Diagnostics']);
  expect(screen.getByRole('heading',{name:'Streaming'})).toBeInTheDocument();
  expect(screen.getByRole('region',{name:'Audio stream parameters'}).className).toContain('border');
 });
});

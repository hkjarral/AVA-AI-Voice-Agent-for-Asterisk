// @vitest-environment jsdom
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { describe, expect, it } from 'vitest';
import { TransportStatusCards, type TransportStatus } from './TransportStatus';
const fixture: TransportStatus = {
 saved: { transport: 'websocket', listener: '0.0.0.0:8787', control_format: 'json', output_pacing: 'legacy' },
 running: { transport: 'websocket', listener: '0.0.0.0:8787', listener_bound: true, control_format: 'json', output_pacing: 'asterisk' },
 saved_matches_running: false, differences: [{ field: 'output_pacing', saved: 'legacy', running: 'asterisk' }],
 asterisk: { version: '22.8.0', media_ws_gate: 'passed' }, modules: { required: ['chan_websocket'], found: ['chan_websocket'], probe: 'ok' },
 secret: { env_var: 'ASTERISK_MEDIA_WS_PASSWORD', present_in_saved_env: true }, tls_enabled: false,
};
describe('Transport status cards', () => {
 it('renders saved and running facts with their qualification boundaries', () => {
  render(<TransportStatusCards status={fixture}/>);
  expect(screen.getByText('1 of 1 required modules found')).toBeInTheDocument();
  expect(screen.getByText('ASTERISK_MEDIA_WS_PASSWORD')).toBeInTheDocument();
  expect(screen.getByText('Presence in .env does not prove the running engine loaded it.')).toBeInTheDocument();
  expect(screen.getByText(/Guidance only/)).toBeInTheDocument();
  expect(screen.getByText(/22.8.0 · version gate passed/)).toBeInTheDocument();
 });
 it('does not present unavailable diagnostics as passed', () => {
  render(<TransportStatusCards status={null}/>);
  expect(screen.getByText('Transport status unavailable')).toBeInTheDocument();
  expect(screen.queryByText(/version gate passed/)).not.toBeInTheDocument();
 });
});

it('labels a saved-selection probe not applicable without implying missing modules', () => {
 render(<TransportStatusCards status={{...fixture,modules:{required:[],found:[],probe:'not_applicable'}}}/>);
 expect(screen.getByText('Not applicable')).toBeVisible();
 expect(screen.queryByText(/required modules found/)).toBeNull();
 expect(screen.getByText(/Guidance only/)).toBeVisible();
});
it('shows an unavailable module probe as not probed', () => {
 render(<TransportStatusCards status={{...fixture,modules:null}}/>);
 expect(screen.getByText('Not probed')).toBeVisible();
 expect(screen.queryByText(/required modules found/)).toBeNull();
});
it('keeps unavailable running-engine facts unknown while retaining saved facts', () => {
 render(<TransportStatusCards status={{...fixture,running:null,saved_matches_running:null,asterisk:{version:null,media_ws_gate:'unknown'}}}/>);
 expect(screen.getByText('Saved: WebSocket · Running: Unknown')).toBeVisible();
 expect(screen.getByText('Listener unknown · Unknown')).toBeVisible();
 expect(screen.getByText('Unknown · version gate unknown')).toBeVisible();
 expect(screen.queryByText(/version gate passed/)).toBeNull();
});
it.each(['failed','unknown'])('preserves a %s version gate without presenting it as passed', media_ws_gate => {
 render(<TransportStatusCards status={{...fixture,asterisk:{version:'20.0.0',media_ws_gate}}}/>);
 expect(screen.getByText(`20.0.0 · version gate ${media_ws_gate}`)).toBeVisible();
 expect(screen.queryByText(/version gate passed/)).toBeNull();
});

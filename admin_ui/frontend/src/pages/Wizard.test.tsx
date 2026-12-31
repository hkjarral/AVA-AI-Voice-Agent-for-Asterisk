// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import { toast } from 'sonner';
import Wizard from './Wizard';

vi.mock('axios');
vi.mock('sonner',()=>({toast:{custom:vi.fn(),success:vi.fn(),warning:vi.fn(),error:vi.fn()}}));
vi.mock('../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: vi.fn() }) }));
const saved = { provider: 'openai_realtime', openai_key: { set: true }, asterisk_host: '127.0.0.1', asterisk_username: 'test', asterisk_password: { set: true }, asterisk_app: 'custom-app' };
describe('Fresh setup journey', () => {
    it('renders the shared page header with the step indicator and Skip Setup action', async () => {
        render(<MemoryRouter><Wizard /></MemoryRouter>);
        expect(screen.getByRole('heading', { level: 1, name: 'Setup wizard' })).toBeTruthy();
        const titleRow = document.querySelector('[data-page-title-row]') as HTMLElement;
        expect(titleRow.querySelector('button')?.textContent).toContain('Skip Setup');
        expect(screen.getByText('1. Welcome')).toBeTruthy();
        expect(screen.getByText('4. Asterisk & Agent')).toBeTruthy();
        await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/wizard/load-config'));
    });
    beforeEach(() => {
        vi.resetAllMocks();
        sessionStorage.clear();
        vi.mocked(axios.get).mockImplementation(async (url) => ({ data:
            url === '/api/wizard/load-config' ? saved :
            url === '/api/wizard/engine-status' ? { running: false, exists: false } :
            url === '/api/wizard/readiness' ? { stage: 'configuration_saved', checks: {}, ready_for_test: false, agent_slug: 'receptionist', destination: 'from-ai-agent,s,1', dialplan: 'Set(AI_AGENT=receptionist)\nStasis(custom-app)' } :
            { catalog: { stt: [], tts: [], llm: [] }, languages: {} }
        }));
        vi.mocked(axios.post).mockResolvedValue({ data: { valid: true, status: 'success' } });
    });
    it('only asks for the RTP address of a remote PBX when using a hostname', async () => {
        render(<MemoryRouter><Wizard /></MemoryRouter>);
        await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/wizard/load-config'));
        fireEvent.click(screen.getByText('Next'));
        fireEvent.click(screen.getByText('Next'));
        await screen.findByText('Set');
        fireEvent.click(screen.getByText('Next'));
        const topology = await screen.findByLabelText('Deployment topology');
        fireEvent.change(screen.getByDisplayValue('127.0.0.1'), { target: { value: 'pbx.example' } });
        fireEvent.change(screen.getByLabelText('Audio transport'), { target: { value: 'externalmedia' } });
        expect(screen.queryByText('Remote Asterisk Detected')).not.toBeInTheDocument();
        fireEvent.change(topology, { target: { value: 'remote' } });
        expect(screen.getByText('Remote Asterisk Detected')).toBeInTheDocument();
        fireEvent.change(topology, { target: { value: 'same_host' } });
        fireEvent.click(screen.getByText('Finish Setup'));
        expect(await screen.findByText('Configuration saved')).toBeTruthy();
        expect(axios.post).toHaveBeenCalledWith('/api/wizard/save', expect.objectContaining({
            deployment_topology: 'same_host', asterisk_host: 'pbx.example', audio_transport: 'externalmedia',
        }));
    });

    it('validates a key, saves the selected topology, then offers engine start and first-call instructions', async () => {
        render(<MemoryRouter><Wizard /></MemoryRouter>);
        await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/wizard/load-config'));
        fireEvent.click(screen.getByText('Next'));
        fireEvent.click(screen.getByText('Next'));
        await screen.findByText('Set');
        const keyGuide=screen.getByText('Set up OpenAI credentials',{selector:'summary'}).closest('details')!;
        expect(keyGuide.querySelectorAll('ol > li').length).toBeGreaterThanOrEqual(5);
        expect(keyGuide.textContent).toContain('Create new secret key');
        fireEvent.click(screen.getByText('Next'));
        await screen.findByLabelText('Deployment topology');
        fireEvent.click(screen.getByRole('button', { name: 'Test Connection' }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/wizard/validate-connection', expect.objectContaining({ username: 'test' })));
        expect(vi.mocked(axios.post).mock.calls.find(([url]) => url.endsWith('/validate-connection'))?.[1]).not.toHaveProperty('password');
        fireEvent.change(screen.getByLabelText('Deployment topology'), { target: { value: 'remote' } });
        fireEvent.change(screen.getByLabelText('AVA media IPv4 address'), { target: { value: '192.0.2.20' } });
        fireEvent.change(screen.getByDisplayValue('127.0.0.1'), { target: { value: '192.0.2.10' } });
        fireEvent.click(screen.getByText('Finish Setup'));
        expect(await screen.findByText('Configuration saved')).toBeTruthy();
        expect(axios.post).toHaveBeenCalledWith('/api/wizard/validate-key', { provider: 'openai' });
        const posted = vi.mocked(axios.post).mock.calls.find(([path]) => path === '/api/wizard/save')?.[1];
        expect(posted).not.toHaveProperty('openai_key');
        expect(posted).not.toHaveProperty('asterisk_password');
        expect(await screen.findByDisplayValue(/AI_AGENT=receptionist/)).toBeTruthy();
        expect(screen.queryByText('Setup Complete!')).toBeNull();
        expect(axios.post).toHaveBeenCalledWith('/api/wizard/save', expect.objectContaining({ deployment_topology: 'remote', media_advertise_host: '192.0.2.20', asterisk_app: 'custom-app' }));
    });
    it('pins PBX preview to saved connection settings and keeps the newly managed ARI login through Finish Setup', async () => {
        const prior = vi.mocked(axios.get).getMockImplementation()!;
        let managed = false;
        vi.mocked(axios.get).mockImplementation(async (url, options) => {
            if (url === '/api/wizard/load-config') return { data: { ...saved, asterisk_password: {set:managed}, asterisk_username: managed ? 'ava_bound' : '' } };
            if (url === '/api/pbx/detect') return { data: { detection: { mode:'automatic', guidance:'Ready.', already_connected:managed }, undo_targets:[] } };
            return prior(url, options);
        });
        vi.mocked(axios.post).mockImplementation(async url => {
            if (url === '/api/pbx/plan') return { data: {plan_id:'b'.repeat(32), plan:{status:'ready', targets:[]}} };
            if (url === '/api/pbx/apply') { managed = true; return {data:{outcome:'applied',message:'Applied.',steps:[]}}; }
            return { data: { valid:true, status:'success' } };
        });
        render(<MemoryRouter><Wizard /></MemoryRouter>);
        await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/wizard/load-config'));
        fireEvent.click(screen.getByText('Next')); fireEvent.click(screen.getByText('Next'));
        await screen.findByText('Set'); fireEvent.click(screen.getByText('Next'));
        await screen.findByRole('button',{name:'Preview changes'});
        const host = screen.getByDisplayValue('127.0.0.1');
        fireEvent.change(host,{target:{value:'192.0.2.10'}});
        expect(screen.queryByRole('button',{name:'Preview changes'})).toBeNull();
        fireEvent.change(host,{target:{value:'127.0.0.1'}});
        fireEvent.click(await screen.findByRole('button',{name:'Preview changes'}));
        fireEvent.click(await screen.findByRole('checkbox',{name:'I approve these changes'}));
        fireEvent.click(screen.getByRole('button',{name:'Apply changes'}));
        await screen.findByDisplayValue('ava_bound');
        fireEvent.click(screen.getByText('Finish Setup'));
        await screen.findByText('Configuration saved');
        const payload = vi.mocked(axios.post).mock.calls.find(([url])=>url==='/api/wizard/save')?.[1];
        expect(payload).toEqual(expect.objectContaining({asterisk_username:'ava_bound',asterisk_app:'custom-app'}));
        expect(payload).not.toHaveProperty('asterisk_password');
    });
    it('keeps a password edited while the previous value is being saved', async () => {
        let completeSave!: () => void;
        const pending = new Promise<void>(resolve => { completeSave = resolve; });
        vi.mocked(axios.post).mockImplementation(async url => {
            if (url === '/api/wizard/save') await pending;
            return { data: { valid: true, status: 'success' } };
        });
        render(<MemoryRouter><Wizard /></MemoryRouter>);
        await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/wizard/load-config'));
        fireEvent.click(screen.getByText('Next'));
        fireEvent.click(screen.getByText('Next'));
        await screen.findByText('Set');
        fireEvent.click(screen.getByText('Next'));
        fireEvent.click(await screen.findByRole('button', { name: 'Replace ARI Password' }));
        const password = screen.getByLabelText('ARI Password');
        fireEvent.change(password, { target: { value: 'first-replacement' } });
        fireEvent.click(screen.getByText('Finish Setup'));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/wizard/save',
            expect.objectContaining({ asterisk_password: 'first-replacement' })));
        fireEvent.change(password, { target: { value: 'later-replacement' } });
        completeSave();
        fireEvent.click(await screen.findByText('Edit setup settings'));
        expect(await screen.findByLabelText('ARI Password')).toHaveValue('later-replacement');
    });
    it('does not validate an unset key and sends only a newly entered replacement', async () => {
        vi.mocked(axios.get).mockResolvedValueOnce({ data: { ...saved, openai_key: { set: false } } });
        render(<MemoryRouter><Wizard /></MemoryRouter>);
        await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/wizard/load-config'));
        fireEvent.click(screen.getByText('Next'));
        fireEvent.click(screen.getByText('Next'));
        await screen.findByText('Not set');
        fireEvent.click(screen.getByText('Next'));
        expect(vi.mocked(axios.post).mock.calls.some(([url]) => url.endsWith('/validate-key'))).toBe(false);
        fireEvent.click(screen.getByRole('button', { name: 'Add OpenAI API Key' }));
        const replacement = 'synthetic-replacement';
        fireEvent.change(screen.getByLabelText('OpenAI API Key'), { target: { value: replacement } });
        fireEvent.click(screen.getByText('Next'));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/wizard/validate-key', { provider: 'openai', api_key: replacement }));
    });
    it('offers Add for the first Google key through the normal wizard without validating an empty marker', async () => {
        vi.mocked(axios.get).mockResolvedValueOnce({data:{...saved,provider:'google_live',google_key:{set:false}}});
        render(<MemoryRouter><Wizard/></MemoryRouter>);
        await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/wizard/load-config'));
        fireEvent.click(screen.getByText('Next'));fireEvent.click(screen.getByText('Next'));
        await screen.findByText('Not set');
        fireEvent.click(screen.getByText('Next'));
        expect(vi.mocked(axios.post).mock.calls.some(([url])=>url.endsWith('/validate-key'))).toBe(false);
        expect(screen.queryByRole('button',{name:'Replace Google API Key'})).toBeNull();
        fireEvent.click(screen.getByRole('button',{name:'Add Google API Key'}));
        expect(screen.getByLabelText('Google API Key')).toHaveFocus();
        fireEvent.change(screen.getByLabelText('Google API Key'),{target:{value:'invented-google-key'}});
        fireEvent.click(screen.getByText('Next'));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/wizard/validate-key',{provider:'google',api_key:'invented-google-key'}));
    });
    it('explains the recommendation without a competing speed promise or changing saved selection', async () => {
        render(<MemoryRouter><Wizard/></MemoryRouter>);
        await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/wizard/load-config'));
        fireEvent.click(screen.getByText('Next'));
        await screen.findByText('Select Your AI Provider');
        expect(screen.getByText(/Recommended badge is a starting suggestion/)).toBeVisible();
        expect(screen.getAllByText('Recommended',{exact:true})).toHaveLength(1);
        expect(screen.queryByText(/Fastest setup|ultra-low latency|<1s/)).toBeNull();
        expect(screen.getByText('OpenAI Realtime',{exact:true}).closest('.border-2')).toHaveClass('border-primary');
        expect(screen.getByText('Google Gemini Live',{exact:true}).closest('.border-2')).not.toHaveClass('border-primary');
    });
    it('resumes a saved installation at the handoff', async () => {
        vi.mocked(axios.get).mockResolvedValueOnce({ data: { ...saved, onboarding: { stage: 'configuration_saved' } } });
        render(<MemoryRouter><Wizard /></MemoryRouter>);
        expect(await screen.findByText('Configuration saved')).toBeTruthy();
        expect(await screen.findByRole('button', { name: 'Confirm successful test call' })).toBeDisabled();
    });
    it('does not claim the engine is running when a start request times out and the container has stopped', async () => {
        vi.mocked(axios.get).mockResolvedValueOnce({ data: { ...saved, onboarding: { stage: 'configuration_saved' } } });
        vi.mocked(axios.post).mockResolvedValueOnce({ data: { started: true, success: false, message: 'Readiness timed out' } });
        render(<MemoryRouter><Wizard /></MemoryRouter>);
        fireEvent.click(await screen.findByRole('button', { name: 'Start AI Engine' }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/wizard/start-engine'));
        await waitFor(() => expect(screen.getByRole('button', { name: 'Start AI Engine' })).toBeEnabled());
        expect(screen.queryByText('AI Engine is running')).toBeNull();
        expect(screen.getByRole('button', { name: 'Confirm successful test call' })).toBeDisabled();
    });
    it('shows structured verified refusal guidance without an object toast or a forward recreate remedy', async () => {
        vi.mocked(axios.get).mockResolvedValueOnce({data:{...saved,onboarding:{stage:'configuration_saved'}}});
        const detail={message:'The original image tag could not be verified.',inspection_command:'safe bound inspection',remediation:'Check the saved image identity before retrying.',host_command:'unsafe forward recreate'};
        vi.mocked(axios.post).mockRejectedValueOnce({response:{status:409,data:{detail}}});
        render(<MemoryRouter><Wizard /></MemoryRouter>);
        fireEvent.click(await screen.findByRole('button',{name:'Start AI Engine'}));
        await waitFor(()=>expect(toast.error).toHaveBeenCalledWith('The original image tag could not be verified.\nCheck the saved image identity before retrying.\nsafe bound inspection'));
        expect(JSON.stringify(vi.mocked(toast.error).mock.calls)).not.toContain('unsafe forward recreate');
        expect(screen.queryByText('AI Engine is running')).toBeNull();
        expect(screen.getByRole('button',{name:'Confirm successful test call'})).toBeDisabled();
    });
    it('blocks saving when existing settings cannot be loaded', async () => {
        vi.mocked(axios.get).mockRejectedValueOnce(new Error('unavailable'));
        render(<MemoryRouter><Wizard /></MemoryRouter>);
        await screen.findByRole('alert');
        fireEvent.click(screen.getByText('Next'));
        expect(screen.getByText('Welcome to the Asterisk AI Voice Agent setup.')).toBeTruthy();
        expect(axios.post).not.toHaveBeenCalled();
    });
});

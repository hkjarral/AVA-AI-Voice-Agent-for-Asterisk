// @vitest-environment jsdom
import {MemoryRouter, Routes, Route} from 'react-router-dom';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import axios from 'axios';
import yaml from 'js-yaml';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {TextInput} from '../components/ui/TextInput';
import PipelinesPage from './PipelinesPage';
import ProfilesPage from './ProfilesPage';

type TestConfig = {
    active_pipeline: string;
    providers: Record<string, { capabilities: string[] }>;
    pipelines: Record<string, { stt: string; llm: string; tts: string; description?: string }>;
    profiles: { default: string; active: { internal_rate_hz: number }; spare?: { internal_rate_hz: number } };
    contexts: Record<string, { profile?: string }>;
};

const mocks = vi.hoisted(() => ({ config: {} as TestConfig, confirm: vi.fn(), error: vi.fn(), custom: vi.fn() }));
vi.mock('axios');
vi.mock('sonner', () => ({ toast: { error: mocks.error, success: vi.fn(), warning: vi.fn(), custom: mocks.custom } }));
vi.mock('../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: mocks.confirm }) }));
vi.mock('../hooks/useRestartRequired', () => ({ useRestartRequired: () => ({ restartRequired: false, refetch: vi.fn().mockResolvedValue(undefined) }) }));
vi.mock('../utils/configCache', () => ({
    getCachedConfig: () => ({ config: mocks.config, yamlError: null }),
    loadConfigYaml: async () => ({ config: mocks.config, yamlError: null }),
}));
// Keep the actual save validation/serialization while avoiding unrelated provider form UI.
vi.mock('../components/config/PipelineForm', () => ({ default: ({ config, onChange }: { config: { description?: string }; onChange: (config: { description?: string }) => void }) => (
    <TextInput aria-label="Pipeline draft" value={config.description || ''} onChange={e => onChange({ ...config, description: e.target.value })} />
) }));

const deferred = () => {
    let resolve!: (value: unknown) => void;
    let reject!: (reason: unknown) => void;
    const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
    return { promise, resolve, reject };
};

beforeEach(() => {
    vi.resetAllMocks();
    mocks.config = {
        active_pipeline: 'active',
        providers: { local_stt: { capabilities: ['stt'] }, local_llm: { capabilities: ['llm'] }, local_tts: { capabilities: ['tts'] } },
        pipelines: {
            active: { stt: 'local_stt', llm: 'local_llm', tts: 'local_tts' },
            spare: { stt: 'local_stt', llm: 'local_llm', tts: 'local_tts' },
        },
        profiles: { default: 'active', active: { internal_rate_hz: 8000 }, spare: { internal_rate_hz: 16000 } },
        contexts: { demo: { profile: 'spare' } },
    };
    mocks.confirm.mockResolvedValue(true);
    vi.mocked(axios.get).mockImplementation(async url => ({ data: url === '/api/agents' ? [] : {} }));
});

type Kind = 'pipeline' | 'profile';
function pageView(_kind:Kind,Page:typeof PipelinesPage) {
    return <MemoryRouter initialEntries={['/pipelines']}><Routes>
        <Route path="/pipelines" element={<Page/>}/><Route path="/pipelines/:name" element={<Page/>}/>
    </Routes></MemoryRouter>;
}
const editor = (kind:Kind) => kind==='pipeline' ? screen.getByTestId('pipeline-settings') : screen.getByRole('dialog');
const queryEditor = (kind:Kind) => kind==='pipeline' ? screen.queryByTestId('pipeline-settings') : screen.queryByRole('dialog');
async function deletionButton(kind:Kind,name:string) {
    if(kind==='pipeline')fireEvent.click(screen.getByLabelText(`More actions for pipeline ${name}`));
    const button=screen.getByRole('button',{name:`Delete ${kind} ${name}`});
    if(name!=='active')await waitFor(()=>expect(button).toBeEnabled());
    return button;
}

for (const [kind, Page] of [['pipeline', PipelinesPage], ['profile', ProfilesPage]] as const) {
    describe(`${kind} pending actions`, () => {
        it('serializes saves, locks the editor while pending, and retains the draft on rejection for retry', async () => {
            const request = deferred();
            vi.mocked(axios.post).mockReturnValueOnce(request.promise).mockResolvedValue({ data: {} });
            const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
            render(pageView(kind,Page));
            await act(async () => undefined);
            fireEvent.click(screen.getByRole('button', { name: `Edit ${kind} spare` }));
            const dialog = editor(kind);
            const input = kind === 'pipeline' ? screen.getByRole('textbox', { name: 'Pipeline draft' }) : within(dialog).getByRole('spinbutton', { name: /Internal Sample Rate/ });
            fireEvent.change(input, { target: { value: kind === 'pipeline' ? 'Keep this draft' : '24000' } });
            const save = within(dialog).getByRole('button', { name: 'Save Changes' });
            // Same event turn: a state-only guard would allow both submissions.
            act(() => { fireEvent.click(save); fireEvent.click(save); });
            await waitFor(()=>expect(axios.post).toHaveBeenCalledTimes(1));
            expect(mocks.custom).not.toHaveBeenCalled();
            expect(save).toBeDisabled();
            expect(save.querySelector('[class*=animate-spin]')).not.toBeNull();
            expect(input).toBeDisabled();
            expect(within(dialog).getByRole('button', { name: 'Cancel' })).toBeDisabled();
            if(kind==='profile')expect(within(dialog).getByRole('button', { name: 'Close' })).toBeDisabled();
            else { fireEvent.click(within(dialog).getByRole('link',{name:'Back to pipelines'}));expect(editor(kind)).toBe(dialog); }
            fireEvent.keyDown(document, { key: 'Escape' });
            expect(dialog).toBeInTheDocument();
            if(kind==='profile')expect(screen.getByRole('button', { name: `Delete ${kind} spare` })).toBeDisabled();
            else expect(screen.queryByRole('button',{name:'Delete pipeline spare'})).not.toBeInTheDocument();
            await act(async () => request.reject(new Error('save failed')));
            // SaveBar reports the rejection once through notify; no legacy toast.error.
            expect(mocks.error).not.toHaveBeenCalledWith('Failed to save configuration', expect.anything());
            expect(mocks.error).not.toHaveBeenCalledWith('Failed to save configuration');
            expect(mocks.custom).toHaveBeenCalledWith(expect.any(Function), {duration:Infinity,position:'bottom-right'});
            expect(save).toBeEnabled();
            expect(input).toHaveValue(kind === 'pipeline' ? 'Keep this draft' : 24000);
            expect(mocks.config.pipelines.spare.description).toBeUndefined();
            expect(mocks.config.profiles.spare?.internal_rate_hz).toBe(16000);
            // The rejection is reported as a persistent error toast; no saved receipt is shown.
            expect(mocks.custom).not.toHaveBeenCalledWith(expect.any(Function),{duration:6000,position:'bottom-right'});
            fireEvent.click(save);
            await waitFor(() => expect(queryEditor(kind)).not.toBeInTheDocument());
            expect(axios.post).toHaveBeenCalledTimes(2);
            if (kind==='pipeline') expect(mocks.custom).toHaveBeenCalledWith(expect.any(Function),{duration:6000,position:'bottom-right'});
            consoleError.mockRestore();
        });

        it('closes only after a delayed successful save, and leaves a remounted editor alone', async () => {
            const request = deferred();
            vi.mocked(axios.post).mockReturnValue(request.promise);
            const first = render(pageView(kind,Page));
            await act(async () => undefined);
            fireEvent.click(screen.getByRole('button', { name: `Edit ${kind} spare` }));
            if (kind==='pipeline') fireEvent.change(screen.getByLabelText('Pipeline draft'),{target:{value:'Edited'}});
            else fireEvent.change(screen.getByRole('spinbutton', {name:/Internal Sample Rate/}), {target:{value:'24000'}});
            fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
            expect(editor(kind)).toBeInTheDocument();
            expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
            await waitFor(()=>expect(axios.post).toHaveBeenCalledTimes(1));
            first.unmount();
            render(pageView(kind,Page));
            await act(async () => undefined);
            fireEvent.click(screen.getByRole('button', { name: `Edit ${kind} spare` }));
            await act(async () => request.resolve({ data: {} }));
            expect(editor(kind)).toBeInTheDocument();
            expect(mocks.custom).not.toHaveBeenCalled();
            if (kind==='pipeline') fireEvent.change(screen.getByLabelText('Pipeline draft'),{target:{value:'Another edit'}});
            else fireEvent.change(screen.getByRole('spinbutton', {name:/Internal Sample Rate/}), {target:{value:'24000'}});
            expect(screen.getByRole('button', { name: 'Save Changes' })).toBeEnabled();
            fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
            await waitFor(() => expect(queryEditor(kind)).not.toBeInTheDocument());
            if (kind==='pipeline') expect(mocks.custom).toHaveBeenCalledTimes(1);
        });

        it('holds the deletion guard through confirmation, releases on cancellation, then deletes once', async () => {
            const confirmation = deferred();
            mocks.confirm.mockReturnValueOnce(confirmation.promise);
            const request = deferred();
            vi.mocked(axios.post).mockReturnValue(request.promise);
            render(pageView(kind,Page));
            await act(async () => undefined);
            const remove = await deletionButton(kind,'spare');
            act(() => { fireEvent.click(remove); fireEvent.click(remove); });
            await waitFor(()=>expect(mocks.confirm).toHaveBeenCalledTimes(1));
            expect(axios.post).not.toHaveBeenCalled();
            await act(async () => confirmation.resolve(false));
            expect(remove).toBeEnabled();
            fireEvent.click(remove);
            await waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1));
            expect(remove).toBeDisabled();
            expect(remove.querySelector('.animate-spin')).not.toBeNull();
            fireEvent.click(remove);
            expect(axios.post).toHaveBeenCalledTimes(1);
            const sent = yaml.load((vi.mocked(axios.post).mock.calls[0][1] as { content: string }).content) as TestConfig;
            expect(sent[`${kind}s`].spare).toBeUndefined();
            if (kind === 'profile') expect(sent.contexts.demo.profile).toBeUndefined();
            if (kind==='pipeline') mocks.config=sent;
            await act(async () => request.resolve({ data: {} }));
            expect(screen.queryByRole('button', { name: `Delete ${kind} spare` })).not.toBeInTheDocument();
        });

        it('recovers from a rejected delete without removing the item and allows retry', async () => {
            const request = deferred();
            vi.mocked(axios.post).mockReturnValueOnce(request.promise).mockImplementation(async (_url,body)=>{
                if (kind==='pipeline') mocks.config=yaml.load((body as {content:string}).content) as TestConfig;
                return {data:{}};
            });
            const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
            render(pageView(kind,Page));
            await act(async () => undefined);
            const remove = await deletionButton(kind,'spare');
            fireEvent.click(remove);
            await waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1));
            await act(async () => request.reject(new Error('delete failed')));
            expect(remove).toBeEnabled();
            if(kind==='pipeline'){
                const failure=screen.getByRole('dialog',{name:'Cannot delete pipeline'});
                expect(within(failure).getByRole('alert')).toHaveTextContent('delete failed');
                expect(remove).toBeInTheDocument();
                fireEvent.click(within(failure).getAllByRole('button',{name:'Close'}).find(button=>button.textContent==='Close')!);
            } else expect(mocks.custom).toHaveBeenCalledWith(expect.any(Function), {duration:Infinity,position:'bottom-right'});
            fireEvent.click(remove);
            await waitFor(() => expect(screen.queryByRole('button', { name: `Delete ${kind} spare` })).not.toBeInTheDocument());
            expect(axios.post).toHaveBeenCalledTimes(2);
            consoleError.mockRestore();
        });
    });
}

it('keeps the profile modal open after failed deletion, then closes it after a successful retry', async () => {
    const request = deferred();
    vi.mocked(axios.post).mockReturnValueOnce(request.promise).mockResolvedValue({ data: {} });
    const consoleError = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    render(<ProfilesPage />);
    await act(async () => undefined);
    fireEvent.click(screen.getByRole('button', { name: 'Edit profile spare' }));
    const dialog = screen.getByRole('dialog');
    const remove = within(dialog).getByRole('button', { name: 'Delete' });
    fireEvent.click(remove);
    await waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1));
    expect(remove).toBeDisabled();
    expect(remove.querySelector('.animate-spin')).not.toBeNull();
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(dialog).toBeInTheDocument();
    await act(async () => request.reject(new Error('failed')));
    expect(remove).toBeEnabled();
    fireEvent.click(remove);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    consoleError.mockRestore();
});

it('preserves the active pipeline deletion guard', async () => {
    render(pageView('pipeline',PipelinesPage));
    await act(async () => undefined);
    const remove=await deletionButton('pipeline','active');
    expect(remove).toBeDisabled();
    fireEvent.click(remove);
    expect(mocks.confirm).not.toHaveBeenCalled();
    expect(axios.post).not.toHaveBeenCalled();
    expect(mocks.error).not.toHaveBeenCalled();
    expect(remove).toBeDisabled();
});

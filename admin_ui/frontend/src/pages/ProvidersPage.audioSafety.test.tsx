// @vitest-environment jsdom

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import axios from 'axios';
import yaml from 'js-yaml';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import ProvidersPage from './ProvidersPage';
import { getActivity } from '../components/ui/notify';
vi.mock('../auth/AuthContext',()=>({useAuth:()=>({user:null,token:null})}));

const mocks = vi.hoisted(() => ({
    config: {} as Record<string, unknown>,
    refetch: vi.fn().mockResolvedValue(undefined),
    confirm: vi.fn().mockResolvedValue(true),
    loadConfigYaml: vi.fn(),
    toastError: vi.fn(),
}));

vi.mock('axios');
vi.mock('sonner', () => ({
    toast: { custom: vi.fn(),
        error: mocks.toastError,
        success: vi.fn(),
        warning: vi.fn(),
        info: vi.fn(),
    },
}));
vi.mock('../hooks/useConfirmDialog', () => ({
    useConfirmDialog: () => ({ confirm: mocks.confirm }),
}));
vi.mock('../hooks/useRestartRequired', () => ({
    useRestartRequired: () => ({
        restartRequired: false,
        refetch: mocks.refetch,
    }),
}));
vi.mock('../utils/configCache', () => ({
    getCachedConfig: () => ({ config: mocks.config, yamlError: null }),
    loadConfigYaml: mocks.loadConfigYaml,
}));

describe('ProvidersPage provider save contracts', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        mocks.confirm.mockResolvedValue(true);
        mocks.loadConfigYaml.mockImplementation(async () => ({
            config: mocks.config,
            yamlError: null,
        }));
        vi.mocked(axios.get).mockResolvedValue({ data: {} });
        vi.mocked(axios.post).mockResolvedValue({ data: {}, status: 200 });
    });

    it('validates, saves and clears speech overrides on a named Grok instance', async () => {
        mocks.config = {
            providers: {
                grok: { type: 'grok', speed: 0.85, turn_detection: { silence_duration_ms: 900, threshold: 0.7 } },
                sales_realtime: { type: 'grok', enabled: true, voice: 'ara', model: 'grok-voice-think-fast-1.0',
                    response_modalities: ['audio'], capabilities: ['stt', 'llm', 'tts'] },
            },
            default_provider: 'sales_realtime',
        };
        vi.mocked(axios.post).mockImplementation(async (url, body) => {
            if (url === '/api/config/yaml') {
                mocks.config = yaml.load((body as { content: string }).content) as Record<string, unknown>;
            }
            return { data: {}, status: 200 };
        });
        render(<MemoryRouter><ProvidersPage /></MemoryRouter>);
        const open = async () => {
            fireEvent.click(await screen.findByRole('button', { name: 'Settings for sales_realtime' }));
            return within(await screen.findByRole('region', { name: 'Edit Provider: sales_realtime' }));
        };
        let dialog = await open();
        fireEvent.click(dialog.getByRole('tab',{name:'Models & voice'}));
        const edit = (label: RegExp, value: string) =>
            fireEvent.change(dialog.getByLabelText(label,{selector:'input,select,textarea'}), { target: { value } });
        const save = () => fireEvent.click(dialog.getByRole('button', { name: 'Save Changes' }));
        const saved = () => (mocks.config.providers as Record<string, Record<string, unknown>>).sales_realtime;

        expect(dialog.getByRole('combobox', { name: 'Model' })).toHaveValue('grok-voice-think-fast-1.0');
        expect(dialog.getByRole('option', { name: /grok-voice-3.0/ })).toBeInTheDocument();
        expect(dialog.getByText('0.85× (inherited)')).toBeInTheDocument();
        expect(dialog.queryByText('Response Modalities')).not.toBeInTheDocument();
        expect(dialog.getByLabelText('Silence (ms)')).toHaveValue(900);
        for (const field of [
            'playback speed', 'reasoning effort', 'transcription language hint',
            'transcription keyterms (one per line)', 'pronunciation replacements (json object)',
            'threshold', 'silence (ms)', 'prefix padding (ms)',
        ]) {
            fireEvent.click(dialog.getByRole('tab',{name:['threshold','silence (ms)','prefix padding (ms)'].includes(field)?'Advanced':'Models & voice'}));
            const help = dialog.getByRole('button', { name: name => name.toLowerCase() === `Help for ${field}`.toLowerCase() });
            fireEvent.focus(help);
            expect(help).toHaveAttribute('aria-describedby', dialog.getByRole('tooltip').id);
            fireEvent.keyDown(help, { key: 'Escape' });
            expect(dialog.queryByRole('tooltip')).not.toBeInTheDocument();
            expect(screen.getByRole('region',{name:'Edit Provider: sales_realtime'})).toBeInTheDocument();
        }
        edit(/Prefix Padding/, '450');
        edit(/^Provider Output Encoding/, 'ulaw');
        expect(dialog.getByLabelText('Provider Output Sample Rate (Hz)')).toHaveValue(8000);
        edit(/Playback speed/, '1.25');
        edit(/Reasoning effort/, 'none');
        edit(/Transcription language hint/, 'es-MX');
        edit(/Transcription keyterms/, 'Acme\nSan José');
        edit(/Pronunciation replacements/, '{"Acme":');
        save();
        expect(mocks.toastError).toHaveBeenCalledWith(expect.stringMatching(/pronunciation replacements/i));
        expect(axios.post).not.toHaveBeenCalledWith('/api/config/yaml', expect.anything());
        await waitFor(()=>expect(dialog.getByRole('button',{name:'Save Changes'})).toBeEnabled());
        edit(/Pronunciation replacements/, '{"Acme":"Ack-mee"}');
        vi.mocked(axios.post).mockRejectedValueOnce(new Error('Save rejected'));
        save();
        // One error toast through notify (recorded in the bell), no second legacy toast.
        await waitFor(() => expect(getActivity().entries[0]?.message).toContain('Save rejected'));
        expect(mocks.toastError).not.toHaveBeenCalledWith('Failed to save configuration', expect.anything());
        expect(dialog.getByLabelText(/Transcription keyterms/,{selector:'input,select,textarea'})).toHaveValue('Acme\nSan José');
        expect(saved()).not.toHaveProperty('keyterms');
        save();
        await waitFor(() => expect(screen.getByRole('button',{name:'Close settings'})).toBeEnabled());
        fireEvent.click(screen.getByRole('button',{name:'Close settings'}));
        await waitFor(() => expect(screen.queryByRole('region',{name:/Edit Provider:/})).not.toBeInTheDocument());
        expect(saved()).toMatchObject({
            speed: 1.25, reasoning_effort: 'none', language_hint: 'es-MX',
            keyterms: ['Acme', 'San José'], pronunciation_replacements: { Acme: 'Ack-mee' }, voice: 'ara',
        });
        dialog = await open();
        fireEvent.click(dialog.getByRole('tab',{name:'Models & voice'}));
        expect(dialog.getByLabelText(/Transcription keyterms/,{selector:'input,select,textarea'})).toHaveValue('Acme\nSan José');
        fireEvent.click(dialog.getByRole('button', { name: 'Reset speed' }));
        edit(/Reasoning effort/, '');
        edit(/Transcription language hint/, '');
        edit(/Transcription keyterms/, '');
        edit(/Pronunciation replacements/, '');
        save();
        await waitFor(() => expect(screen.getByRole('button',{name:'Close settings'})).toBeEnabled());
        fireEvent.click(screen.getByRole('button',{name:'Close settings'}));
        await waitFor(() => expect(screen.queryByRole('region',{name:/Edit Provider:/})).not.toBeInTheDocument());
        for (const field of ['speed', 'reasoning_effort', 'language_hint', 'keyterms', 'pronunciation_replacements']) {
            expect(saved()).not.toHaveProperty(field);
        }
        expect(saved()).toMatchObject({
            voice: 'ara', model: 'grok-voice-think-fast-1.0', response_modalities: ['audio'],
            turn_detection: { silence_duration_ms: 900, threshold: 0.7, prefix_padding_ms: 450 },
        });
    }, 15000);

    it.each([
        { field: 'connect_total_timeout_sec', label: 'Maximum connection wait (sec)', fallback: null },
        { field: 'connect_timeout_sec', label: 'Connection timeout per attempt (sec)', fallback: 10 },
        { field: 'connect_max_retries', label: 'Initial connection retries', fallback: 0 },
    ])('removes cleared $field through save and reopen', async ({ field, label, fallback }) => {
        mocks.config = {
            providers: {
                openai_realtime: {
                    type: 'openai_realtime',
                    capabilities: ['stt', 'llm', 'tts'],
                    enabled: true,
                    model: 'gpt-realtime',
                    connect_timeout_sec: 8,
                    connect_max_retries: 1,
                    connect_total_timeout_sec: 25,
                },
            },
            default_provider: 'openai_realtime',
        };
        vi.mocked(axios.post).mockImplementation(async (url, body) => {
            if (url === '/api/config/yaml') {
                mocks.config = yaml.load((body as { content: string }).content) as Record<string, unknown>;
            }
            return { data: {}, status: 200 };
        });
        render(<MemoryRouter><ProvidersPage /></MemoryRouter>);
        fireEvent.click(await screen.findByRole('button', { name: 'Settings for openai_realtime' }));
        const dialog = await screen.findByRole('region', { name: 'Edit Provider: openai_realtime' });
        fireEvent.change(within(dialog).getByLabelText(label), { target: { value: '' } });
        expect(within(dialog).getByLabelText(label)).toHaveValue(fallback);
        // A later edit must not restore the deleted field from the original config.
        fireEvent.click(within(dialog).getByLabelText('Enabled'));
        fireEvent.click(within(dialog).getByRole('button', { name: 'Save Changes' }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith(
            '/api/config/yaml', expect.objectContaining({ content: expect.any(String) }),
        ));
        const providers = mocks.config.providers as Record<string, Record<string, unknown>>;
        expect(providers.openai_realtime).not.toHaveProperty(field);
        expect(providers.openai_realtime.enabled).toBe(false);
        for (const [otherField, value] of Object.entries({
            connect_timeout_sec: 8, connect_max_retries: 1, connect_total_timeout_sec: 25,
        })) {
            if (otherField !== field) expect(providers.openai_realtime[otherField]).toBe(value);
        }
        await waitFor(() => expect(screen.getByRole('button',{name:'Close settings'})).toBeEnabled());
        fireEvent.click(screen.getByRole('button',{name:'Close settings'}));
        await waitFor(() => expect(screen.queryByRole('region',{name:/Edit Provider:/})).not.toBeInTheDocument());
        fireEvent.click(screen.getByRole('button', { name: 'Settings for openai_realtime' }));
        const reopened = await screen.findByRole('region', { name: 'Edit Provider: openai_realtime' });
        expect(within(reopened).getByLabelText(label)).toHaveValue(fallback);
    });

    it.each([
        {
            label: 'explicit GA',
            apiVersion: 'ga',
            expectedEncoding: 'linear16',
            expectedRate: 24000,
        },
        {
            label: 'the omitted API version that defaults to GA',
            apiVersion: undefined,
            expectedEncoding: 'linear16',
            expectedRate: 24000,
        },
        {
            label: 'Beta',
            apiVersion: 'beta',
            expectedEncoding: 'mulaw',
            expectedRate: 8000,
        },
    ])('serializes the correct audio pair for $label', async ({
        apiVersion,
        expectedEncoding,
        expectedRate,
    }) => {
        mocks.config = {
            providers: {
                openai_realtime: {
                    type: 'openai_realtime',
                    capabilities: ['stt', 'llm', 'tts'],
                    enabled: true,
                    ...(apiVersion ? { api_version: apiVersion } : {}),
                    output_encoding: 'mulaw',
                    output_sample_rate_hz: 8000,
                    model: 'gpt-realtime',
                    voice: 'alloy',
                },
            },
            default_provider: 'openai_realtime',
        };

        render(
            <MemoryRouter>
                <ProvidersPage />
            </MemoryRouter>,
        );

        fireEvent.click(await screen.findByRole('button', { name: 'Settings for openai_realtime' }));
        const dialog = await screen.findByRole('region', {
            name: 'Edit Provider: openai_realtime',
        });
        fireEvent.change(within(dialog).getByPlaceholderText(/^Acme /), {target:{value:'Synthetic desk'}});
        fireEvent.click(within(dialog).getByRole('button', { name: 'Save Changes' }));

        await waitFor(() => {
            expect(axios.post).toHaveBeenCalledWith(
                '/api/config/yaml',
                expect.objectContaining({ content: expect.any(String) }),
            );
        });
        const saveCall = vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml');
        expect(saveCall).toBeDefined();
        const body = saveCall?.[1] as { content: string };
        const saved = yaml.load(body.content) as {
            providers: Record<string, Record<string, unknown>>;
        };
        expect(saved.providers.openai_realtime.output_encoding).toBe(expectedEncoding);
        expect(saved.providers.openai_realtime.output_sample_rate_hz).toBe(expectedRate);
        if (apiVersion === undefined) {
            expect(saved.providers.openai_realtime).not.toHaveProperty('api_version');
        } else {
            expect(saved.providers.openai_realtime.api_version).toBe(apiVersion);
        }
    });

    it('does not replace provider B form data when provider A reset completes late', async () => {
        mocks.config = {
            providers: {
                provider_a: {
                    type: 'openai_realtime',
                    capabilities: ['stt', 'llm', 'tts'],
                    model: 'gpt-realtime',
                },
                provider_b: {
                    type: 'deepgram',
                    capabilities: ['stt', 'llm', 'tts'],
                    model: 'nova-3',
                },
            },
        };
        let resolveResetFetch: (value: unknown) => void = () => undefined;
        const resetFetch = new Promise((resolve) => {
            resolveResetFetch = resolve;
        });

        render(
            <MemoryRouter>
                <ProvidersPage />
            </MemoryRouter>,
        );

        fireEvent.click(await screen.findByRole('button', { name: 'Settings for provider_a' }));
        const providerADialog = await screen.findByRole('region', {
            name: 'Edit Provider: provider_a',
        });
        fireEvent.click(within(providerADialog).getByRole('tab',{name:'Audio'}));
        mocks.loadConfigYaml.mockReturnValueOnce(resetFetch);
        fireEvent.click(within(providerADialog).getByRole('button', {
            name: 'Restore audio defaults',
        }));
        await waitFor(() => expect(mocks.loadConfigYaml).toHaveBeenCalledTimes(2));

        fireEvent.click(within(providerADialog).getByRole('button', { name: 'Close settings' }));
        fireEvent.click(screen.getByRole('button', { name: 'Settings for provider_b' }));
        const providerBDialog = await screen.findByRole('region', {
            name: 'Edit Provider: provider_b',
        });
        expect(within(providerBDialog).getByDisplayValue('provider_b')).toBeInTheDocument();

        await act(async () => {
            resolveResetFetch({
                config: {
                    providers: {
                        provider_a: {
                            type: 'openai_realtime',
                            capabilities: ['stt', 'llm', 'tts'],
                            model: 'reset-a',
                        },
                        provider_b: {
                            type: 'deepgram',
                            capabilities: ['stt', 'llm', 'tts'],
                            model: 'nova-3',
                        },
                    },
                },
                yamlError: null,
            });
        });

        await waitFor(() => {
            expect(within(providerBDialog).getByDisplayValue('provider_b')).toBeInTheDocument();
        });
        expect(within(providerBDialog).queryByDisplayValue('provider_a')).not.toBeInTheDocument();
    });

    it('does not restore a deleted Google credentials path on provider save', async () => {
        mocks.config = {
            providers: {
                google_live: {
                    type: 'google_live',
                    capabilities: ['stt', 'llm', 'tts'],
                    enabled: true,
                    use_vertex_ai: true,
                    llm_model: 'gemini-live-2.5-flash-native-audio',
                    credentials_path:
                        '/app/project/secrets/providers/google_live/vertex-service-account.json',
                },
            },
            default_provider: 'google_live',
        };
        vi.mocked(axios.get).mockImplementation(async url => {
            if (url === '/api/config/vertex-ai/regions') {
                return { data: { regions: [] } };
            }
            if (url === '/api/config/providers/google_live/credentials') {
                return {
                    data: {
                        credentials: {
                            'vertex-json': {
                                uploaded: true,
                                configured: true,
                                filename: 'vertex-service-account.json',
                            },
                        },
                    },
                };
            }
            return { data: {} };
        });
        vi.mocked(axios.delete).mockResolvedValue({ data: {} });

        render(
            <MemoryRouter>
                <ProvidersPage />
            </MemoryRouter>,
        );

        fireEvent.click(await screen.findByRole('button', { name: 'Settings for google_live' }));
        const dialog = await screen.findByRole('region', {
            name: 'Edit Provider: google_live',
        });
        fireEvent.click(await within(dialog).findByTitle('Delete credentials'));
        await waitFor(() =>
            expect(axios.delete).toHaveBeenCalledWith(
                '/api/config/providers/google_live/credentials/vertex-json',
            ),
        );
        fireEvent.click(within(dialog).getByRole('button', { name: 'Save Changes' }));

        await waitFor(() => {
            expect(axios.post).toHaveBeenCalledWith(
                '/api/config/yaml',
                expect.objectContaining({ content: expect.any(String) }),
            );
        });
        const saveCall = vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml');
        const saved = yaml.load((saveCall?.[1] as { content: string }).content) as {
            providers: Record<string, Record<string, unknown>>;
        };
        expect(saved.providers.google_live).not.toHaveProperty('credentials_path');
    });

    it('removes stale Flux-only fields when Deepgram is saved with Nova-3', async () => {
        mocks.config = {
            providers: {
                deepgram: {
                    type: 'deepgram',
                    capabilities: ['stt', 'llm', 'tts'],
                    enabled: true,
                    model: 'nova-3',
                    agent_language: 'es',
                    tts_model: 'aura-2-celeste-es',
                    version: 'v2',
                    eot_threshold: 0.7,
                    eager_eot_threshold: 0.5,
                    keyterms: ['Asterisk'],
                },
            },
            default_provider: 'deepgram',
        };

        render(
            <MemoryRouter>
                <ProvidersPage />
            </MemoryRouter>,
        );

        fireEvent.click(await screen.findByRole('button', { name: 'Settings for deepgram' }));
        const dialog = await screen.findByRole('region', {
            name: 'Edit Provider: deepgram',
        });
        fireEvent.change(within(dialog).getByPlaceholderText(/^Acme /), {target:{value:'Synthetic desk'}});
        fireEvent.click(within(dialog).getByRole('button', { name: 'Save Changes' }));

        await waitFor(() => {
            expect(axios.post).toHaveBeenCalledWith(
                '/api/config/yaml',
                expect.objectContaining({ content: expect.any(String) }),
            );
        });
        const saveCall = vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml');
        const body = saveCall?.[1] as { content: string };
        const saved = yaml.load(body.content) as {
            providers: Record<string, Record<string, unknown>>;
        };
        expect(saved.providers.deepgram.model).toBe('nova-3');
        expect(saved.providers.deepgram).not.toHaveProperty('version');
        expect(saved.providers.deepgram).not.toHaveProperty('eot_threshold');
        expect(saved.providers.deepgram).not.toHaveProperty('eager_eot_threshold');
        expect(saved.providers.deepgram).not.toHaveProperty('keyterms');
    });

    it('preserves version and tuning fields for a custom Deepgram model', async () => {
        mocks.config = {
            providers: {
                deepgram: {
                    type: 'deepgram',
                    capabilities: ['stt', 'llm', 'tts'],
                    enabled: true,
                    model: 'customer-private-model',
                    agent_language: 'en',
                    tts_model: 'aura-2-luna-en',
                    version: 'private-v2',
                    eot_threshold: 0.8,
                    eager_eot_threshold: 0.4,
                    keyterms: ['PrivateTerm'],
                },
            },
            default_provider: 'deepgram',
        };

        render(
            <MemoryRouter>
                <ProvidersPage />
            </MemoryRouter>,
        );

        fireEvent.click(await screen.findByRole('button', { name: 'Settings for deepgram' }));
        const dialog = await screen.findByRole('region', {
            name: 'Edit Provider: deepgram',
        });
        fireEvent.change(within(dialog).getByPlaceholderText(/^Acme /), {target:{value:'Synthetic desk'}});
        fireEvent.click(within(dialog).getByRole('button', { name: 'Save Changes' }));

        await waitFor(() => {
            expect(axios.post).toHaveBeenCalledWith(
                '/api/config/yaml',
                expect.objectContaining({ content: expect.any(String) }),
            );
        });
        const saveCall = vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml');
        const body = saveCall?.[1] as { content: string };
        const saved = yaml.load(body.content) as {
            providers: Record<string, Record<string, unknown>>;
        };
        expect(saved.providers.deepgram).toEqual(
            expect.objectContaining({
                model: 'customer-private-model',
                version: 'private-v2',
                eot_threshold: 0.8,
                eager_eot_threshold: 0.4,
                keyterms: ['PrivateTerm'],
            }),
        );
    });

    it('serializes the OpenAI Realtime template with the GA output contract', async () => {
        mocks.config = { providers: {} };

        render(
            <MemoryRouter>
                <ProvidersPage />
            </MemoryRouter>,
        );

        fireEvent.click(await screen.findByRole('button', { name: 'Add from templates' }));
        const dialog = await screen.findByRole('dialog', { name: 'Add Provider Templates' });
        fireEvent.click(within(dialog).getByRole('checkbox', { name: /OpenAI Realtime/i }));
        fireEvent.click(within(dialog).getByRole('button', { name: 'Add Selected' }));

        await waitFor(() => {
            expect(axios.post).toHaveBeenCalledWith(
                '/api/config/yaml',
                expect.objectContaining({ content: expect.any(String) }),
            );
        });
        const saveCall = vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml');
        const body = saveCall?.[1] as { content: string };
        const saved = yaml.load(body.content) as {
            providers: Record<string, Record<string, unknown>>;
        };
        expect(saved.providers.openai_realtime).toMatchObject({
            api_version: 'ga',
            output_encoding: 'linear16',
            output_sample_rate_hz: 24000,
        });
    });

    it('offers and serializes the DeepSeek modular LLM template', async () => {
        mocks.config = { providers: {} };

        render(
            <MemoryRouter>
                <ProvidersPage />
            </MemoryRouter>,
        );

        fireEvent.click(await screen.findByRole('button', { name: 'Add from templates' }));
        const dialog = await screen.findByRole('dialog', { name: 'Add Provider Templates' });
        fireEvent.click(within(dialog).getByRole('checkbox', { name: /DeepSeek LLM/i }));
        fireEvent.click(within(dialog).getByRole('button', { name: 'Add Selected' }));

        await waitFor(() => {
            expect(axios.post).toHaveBeenCalledWith(
                '/api/config/yaml',
                expect.objectContaining({ content: expect.any(String) }),
            );
        });
        const saveCall = vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml');
        const body = saveCall?.[1] as { content: string };
        const saved = yaml.load(body.content) as {
            providers: Record<string, Record<string, unknown>>;
        };
        expect(saved.providers.deepseek_llm).toMatchObject({
            enabled: false,
            type: 'openai',
            capabilities: ['llm'],
            chat_base_url: 'https://api.deepseek.com',
            api_key_env: 'DEEPSEEK_API_KEY',
            chat_model: 'deepseek-flash',
        });
    });

    it('offers and serializes the Google Gemini modular LLM template', async () => {
        mocks.config = {
            providers: {
                existing_llm: {
                    enabled: true,
                    type: 'openai',
                    capabilities: ['llm'],
                    chat_model: 'existing-model',
                },
            },
        };

        render(
            <MemoryRouter>
                <ProvidersPage />
            </MemoryRouter>,
        );

        fireEvent.click(await screen.findByRole('button', { name: 'Add from templates' }));
        const dialog = await screen.findByRole('dialog', { name: 'Add Provider Templates' });
        fireEvent.click(within(dialog).getByRole('checkbox', { name: /Google Gemini LLM/i }));
        fireEvent.click(within(dialog).getByRole('button', { name: 'Add Selected' }));

        await waitFor(() => {
            expect(axios.post).toHaveBeenCalledWith(
                '/api/config/yaml',
                expect.objectContaining({ content: expect.any(String) }),
            );
        });
        const saveCall = vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml');
        const body = saveCall?.[1] as { content: string };
        const saved = yaml.load(body.content) as {
            providers: Record<string, Record<string, unknown>>;
        };
        expect(saved.providers.existing_llm).toMatchObject({
            enabled: true,
            chat_model: 'existing-model',
        });
        expect(saved.providers.google_llm).toEqual({
            enabled: false,
            type: 'google',
            capabilities: ['llm'],
            api_key_env: 'GOOGLE_API_KEY',
            llm_base_url: 'https://generativelanguage.googleapis.com/v1',
            llm_model: 'gemini-3.8-flash',
        });
    });
});

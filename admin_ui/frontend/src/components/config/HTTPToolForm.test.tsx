// @vitest-environment jsdom
import savedPayload from '@/pages/__payloads__/HTTPToolForm.json';
import { describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import axios from 'axios';
import HTTPToolForm from './HTTPToolForm';

vi.mock('../../auth/AuthContext', () => ({
    useAuth: () => ({ token: 'test-token' }),
}));

vi.mock('../../hooks/useConfirmDialog', () => ({
    useConfirmDialog: () => ({ confirm: vi.fn() }),
}));

vi.mock('axios', () => ({
    default: {
        get: vi.fn().mockResolvedValue({ data: { providers: [] } }),
        post: vi.fn().mockResolvedValue({ data: {valid:true,issues:[],references:[],variables:[],example_body:'{}',preview:{}} }),
    },
}));

const renderForm = (phase: 'pre_call' | 'in_call' | 'post_call') =>
    render(<HTTPToolForm config={{}} onChange={vi.fn()} phase={phase} />);

const expectThemeAwareControl = (control: HTMLElement) => {
    expect(control).toHaveClass('bg-background');
    expect(control).toHaveClass('text-foreground');
    expect(control).toHaveClass('caret-foreground');
    expect(control).toHaveClass('placeholder:text-muted-foreground');
};

describe('HTTPToolForm editor colors', () => {
    it.each([
        ['https://fixture.invalid/«secret:signed»', 'generic_http_lookup'],
        [{origin: 'https://fixture.invalid', set: true}, 'generic_http_lookup'],
        [{origin: 'https://fixture.invalid', set: true}, 'a2a_agent'],
    ] as const)('shows a saved destination and requires a complete replacement', (url, kind) => {
        render(<HTTPToolForm phase={kind === 'a2a_agent' ? 'in_call' : 'pre_call'} onChange={vi.fn()} config={{lookup: {
            kind, phase: kind === 'a2a_agent' ? 'in_call' : 'pre_call', enabled: true,
            [kind === 'a2a_agent' ? 'agent_url' : 'url']: url, method: 'GET', headers: {},
        }}} />);
        fireEvent.click(screen.getByRole('button', {name: 'Edit lookup'}));
        expect(screen.getAllByText('https://fixture.invalid', {exact:false}).length).toBeGreaterThan(0);
        expect(document.body.textContent).not.toContain('«secret:');
        fireEvent.click(screen.getByRole('button', {name: 'Replace URL'}));
        const field = screen.getByRole('textbox', {name: kind === 'a2a_agent' ? 'Agent endpoint' : 'URL'});
        expect(field).toHaveValue('');
        fireEvent.change(field, {target: {value:'https://replacement.invalid/complete'}});
        expect(field).toHaveValue('https://replacement.invalid/complete');
    });

    it.each(['Content-Type', ' content-type '])('Use example replaces a pending %s row before review and save', async (headerName) => {
        const onChange = vi.fn();
        render(<HTTPToolForm phase="pre_call" onChange={onChange} config={{lookup: {
            kind: 'generic_http_lookup', phase: 'pre_call', enabled: true,
            url: 'https://example.com', method: 'POST', headers: {},
        }}} />);
        fireEvent.click(screen.getByRole('button', {name: 'Edit lookup'}));
        fireEvent.change(screen.getByPlaceholderText('Header name'), {target: {value: headerName}});
        fireEvent.change(screen.getByPlaceholderText('Value (use ${VAR} for secrets)'), {target: {value: 'text/plain'}});
        const useExample = screen.getByRole('button', {name: 'Use example'});
        await waitFor(() => expect(useExample).toBeEnabled());
        fireEvent.click(useExample);
        expect(screen.getByPlaceholderText('Header name')).toHaveValue('');
        expect(screen.getByPlaceholderText('Value (use ${VAR} for secrets)')).toHaveValue('');
        await waitFor(() => expect(screen.getByRole('button', {name: 'Save'})).toBeEnabled());
        fireEvent.click(screen.getByRole('button', {name: 'Save'}));
        expect(onChange.mock.calls[0][0]).toEqual(savedPayload);
        expect(onChange.mock.calls[0][0].lookup.headers).toEqual({'Content-Type': 'application/json'});
        expect(onChange.mock.calls[0][0].lookup.body_template).toBe('{}');
    });

    it('keeps persistence opt-in and saves the per-output correction policy', async () => {
        const onChange = vi.fn();
        render(
            <HTTPToolForm
                phase="pre_call"
                onChange={onChange}
                config={{
                    crm_lookup: {
                        kind: 'generic_http_lookup',
                        phase: 'pre_call',
                        enabled: true,
                        is_global: false,
                        url: 'https://crm.example.com/contact',
                        method: 'GET',
                        headers: {},
                        output_variables: { customer_tier: 'contact.tier' },
                    },
                }}
            />
        );

        fireEvent.click(screen.getByRole('button', { name: 'Edit crm_lookup' }));
        const persist = screen.getByRole('checkbox', { name: 'Persist in Call History' });
        const correct = screen.getByRole('checkbox', { name: 'Allow Agent to correct' });
        expect(persist).not.toBeChecked();
        expect(correct).toBeDisabled();

        fireEvent.click(persist);
        expect(correct).toBeEnabled();
        fireEvent.click(correct);
        await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled());
        fireEvent.click(screen.getByRole('button', { name: 'Save' }));

        expect(onChange).toHaveBeenCalledOnce();
        expect(onChange.mock.calls[0][0].crm_lookup.call_metadata_fields).toEqual({
            customer_tier: {
                persist: true,
                correctable: true,
                max_length: 1024,
            },
        });
    });

    it('styles pre-call header, query, output, and body controls for dark mode', async () => {
        renderForm('pre_call');
        fireEvent.click(screen.getByRole('button', { name: '+ Add tool' }));

        expectThemeAwareControl(screen.getByPlaceholderText('Header name'));
        expectThemeAwareControl(screen.getByPlaceholderText('Value (use ${VAR} for secrets)'));
        expectThemeAwareControl(screen.getByPlaceholderText('Parameter name (e.g., phone)'));
        expectThemeAwareControl(screen.getByPlaceholderText('Value (e.g., {caller_number})'));
        expectThemeAwareControl(screen.getByPlaceholderText('Variable name (e.g., customer_name)'));
        expectThemeAwareControl(screen.getByPlaceholderText('JSON path (e.g., contact.name)'));

        fireEvent.change(screen.getByLabelText('Method'), { target: { value: 'POST' } });
        expectThemeAwareControl(
            screen.getByPlaceholderText('{"phone": "{caller_number}", "context": "{context_name}"}')
        );
    });

    it('starts GET lookups without a JSON header and clears a hidden body on method change', async () => {
        renderForm('pre_call');
        fireEvent.click(screen.getByRole('button', { name: '+ Add tool' }));

        expect(screen.queryByText(/Content-Type: application\/json/)).not.toBeInTheDocument();
        fireEvent.change(screen.getByLabelText('Method'), { target: { value: 'POST' } });
        expect(screen.getByText(/Content-Type: application\/json/)).toBeInTheDocument();
        const body = screen.getByPlaceholderText(
            '{"phone": "{caller_number}", "context": "{context_name}"}'
        );
        fireEvent.change(body, { target: { value: '{"stale":true}' } });
        fireEvent.change(screen.getByLabelText('Method'), { target: { value: 'GET' } });
        expect(screen.queryByDisplayValue('{"stale":true}')).not.toBeInTheDocument();
        fireEvent.change(screen.getByLabelText('Method'), { target: { value: 'POST' } });
        expect(
            screen.getByPlaceholderText('{"phone": "{caller_number}", "context": "{context_name}"}')
        ).toHaveValue('');
    });

    it('preserves a configured body when switching from POST to DELETE', async () => {
        renderForm('pre_call');
        fireEvent.click(screen.getByRole('button', { name: '+ Add tool' }));
        fireEvent.change(screen.getByLabelText('Method'), { target: { value: 'POST' } });
        const body = screen.getByPlaceholderText(
            '{"phone": "{caller_number}", "context": "{context_name}"}'
        );
        fireEvent.change(body, { target: { value: '{"delete":true}' } });
        fireEvent.change(screen.getByLabelText('Method'), { target: { value: 'DELETE' } });

        expect(screen.getByDisplayValue('{"delete":true}')).toBeInTheDocument();
    });

    it('styles in-call parameter, query, output, body, and description controls', async () => {
        renderForm('in_call');
        fireEvent.click(screen.getByRole('button', { name: '+ Add tool' }));

        expectThemeAwareControl(screen.getByPlaceholderText('Header name'));
        expectThemeAwareControl(
            screen.getByPlaceholderText(
                /Describe what this tool does and when the AI should use it/
            )
        );
        expectThemeAwareControl(screen.getByPlaceholderText('Parameter name'));
        expectThemeAwareControl(screen.getByPlaceholderText('Value (e.g., {date})'));
        expectThemeAwareControl(screen.getByPlaceholderText('Variable name (e.g., available)'));
        expectThemeAwareControl(screen.getByPlaceholderText('JSON path (e.g., data.available)'));
        expectThemeAwareControl(
            screen.getByPlaceholderText(
                '{"caller": "{caller_number}", "date": "{date}", "time": "{time}"}'
            )
        );

        fireEvent.click(screen.getByRole('button', { name: 'Add Parameter' }));
        expectThemeAwareControl(screen.getByPlaceholderText('Name'));
        expectThemeAwareControl(screen.getByPlaceholderText('Description for AI'));
        expectThemeAwareControl(screen.getByDisplayValue('string'));
    });

    it('styles shared headers and the post-call payload control', async () => {
        renderForm('post_call');
        fireEvent.click(screen.getByRole('button', { name: '+ Add tool' }));

        expectThemeAwareControl(screen.getByPlaceholderText('Header name'));
        expectThemeAwareControl(screen.getByPlaceholderText('Value (use ${VAR} for secrets)'));
        const payload = screen.getByRole('dialog').querySelector('textarea');
        expect(payload).not.toBeNull();
        expectThemeAwareControl(payload!);
        expect((payload as HTMLTextAreaElement).value).toContain('"summary": {summary_json}');
    });

    it('surfaces configured LLM selection, timeout, and editable prompt', async () => {
        vi.mocked(axios.get).mockResolvedValueOnce({
            data: {
                providers: [
                    {
                        key: 'deepseek_llm',
                        label: 'DeepSeek',
                        type: 'openai',
                        model: 'deepseek-chat',
                        enabled: true,
                        credential_required: true,
                        credential_configured: true,
                        ready: true,
                        readiness: 'ready',
                    },
                ],
            },
        });
        renderForm('post_call');
        fireEvent.click(screen.getByRole('button', { name: '+ Add tool' }));
        fireEvent.click(screen.getByLabelText('Generate AI Summary'));

        await waitFor(() =>
            expect(screen.getByLabelText('Summary Provider')).toHaveTextContent(
                'DeepSeek — deepseek-chat — ready'
            )
        );
        expect(screen.getByLabelText('Max Summary Words')).toHaveValue(100);
        expect(screen.getByLabelText('Summary Timeout (ms)')).toHaveValue(15000);
        const prompt = screen.getByLabelText('Summary Prompt');
        expect((prompt as HTMLTextAreaElement).value).toContain('{max_words}');

        fireEvent.change(prompt, { target: { value: 'Return a {max_words}-word CRM note.' } });
        expect(prompt).toHaveValue('Return a {max_words}-word CRM note.');
        fireEvent.click(screen.getByRole('button', { name: 'Reset to recommended' }));
        expect((prompt as HTMLTextAreaElement).value).toContain("caller's main request");
    });

    it('shows the effective legacy OpenAI provider and verifies its API key', async () => {
        vi.mocked(axios.get).mockResolvedValueOnce({
            data: {
                providers: [],
                legacy_provider: {
                    key: '',
                    label: 'OpenAI (legacy default)',
                    type: 'openai',
                    model: 'gpt-6-luna',
                    enabled: true,
                    credential_required: true,
                    credential_configured: true,
                    ready: true,
                    readiness: 'ready',
                    legacy: true,
                },
            },
        });
        const onChange = vi.fn();
        const legacyConfig = {
            legacy_hook: {
                kind: 'generic_webhook',
                phase: 'post_call',
                enabled: true,
                is_global: true,
                url: 'https://hooks.example.com/original',
                method: 'POST',
                generate_summary: true,
                summary_max_words: 100,
                summary_timeout_ms: 15000,
                summary_prompt: 'Summarize in {max_words} words.',
            },
        };
        render(<HTTPToolForm config={legacyConfig} onChange={onChange} phase="post_call" />);

        fireEvent.click(screen.getByRole('button', { name: 'Edit legacy_hook' }));
        await waitFor(() =>
            expect(screen.getByLabelText('Summary Provider')).toHaveTextContent(
                'OpenAI (legacy default) — gpt-6-luna — ready'
            )
        );
        expect(screen.getByRole('status')).toHaveTextContent(
            'API key configured — provider is ready'
        );
        expect(screen.getByRole('status')).toHaveTextContent('OPENAI_API_KEY and gpt-6-luna');

        fireEvent.change(screen.getByLabelText('Summary Prompt'), {
            target: { value: 'Create a {max_words}-word CRM summary.' },
        });
        await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled());
        fireEvent.click(screen.getByRole('button', { name: 'Save' }));

        expect(onChange).toHaveBeenCalledOnce();
        expect(onChange.mock.calls[0][0].legacy_hook.summary_prompt).toBe(
            'Create a {max_words}-word CRM summary.'
        );
        expect(onChange.mock.calls[0][0].legacy_hook.summary_provider).toBeUndefined();
    });

    it('shows a missing API key immediately and blocks the broken selection', async () => {
        vi.mocked(axios.get).mockResolvedValueOnce({
            data: {
                providers: [
                    {
                        key: 'deepseek_llm',
                        label: 'DeepSeek',
                        type: 'openai',
                        model: 'deepseek-v4-flash',
                        enabled: true,
                        credential_required: true,
                        credential_configured: false,
                        ready: false,
                        readiness: 'credential_missing',
                    },
                ],
            },
        });
        const onChange = vi.fn();
        const config = {
            summary_hook: {
                kind: 'generic_webhook',
                phase: 'post_call',
                enabled: true,
                is_global: true,
                url: 'https://hooks.example.com/post-call',
                method: 'POST',
                generate_summary: true,
                summary_provider: 'deepseek_llm',
                summary_max_words: 100,
                summary_timeout_ms: 15000,
                summary_prompt: 'Summarize in {max_words} words.',
            },
        };
        render(<HTTPToolForm config={config} onChange={onChange} phase="post_call" />);

        fireEvent.click(screen.getByRole('button', { name: 'Edit summary_hook' }));
        await waitFor(() =>
            expect(screen.getByRole('status')).toHaveTextContent('API key is not configured')
        );
        expect(screen.getByLabelText('Summary Provider')).toHaveTextContent(
            'DeepSeek — deepseek-v4-flash — API key missing'
        );
        await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled());
        fireEvent.click(screen.getByRole('button', { name: 'Save' }));

        expect(onChange).not.toHaveBeenCalled();
    });

    it('allows unrelated saves for an unchanged legacy summary configuration', async () => {
        const onChange = vi.fn();
        const legacyConfig = {
            legacy_hook: {
                kind: 'generic_webhook',
                phase: 'post_call',
                enabled: true,
                is_global: true,
                url: 'https://hooks.example.com/original',
                method: 'POST',
                generate_summary: true,
                summary_max_words: 100,
                summary_timeout_ms: 15000,
                summary_prompt: 'Summarize in {max_words} words.',
            },
        };
        render(<HTTPToolForm config={legacyConfig} onChange={onChange} phase="post_call" />);

        fireEvent.click(screen.getByRole('button', { name: 'Edit legacy_hook' }));
        fireEvent.change(screen.getByLabelText('URL'), {
            target: { value: 'https://hooks.example.com/updated' },
        });
        await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled());
        fireEvent.click(screen.getByRole('button', { name: 'Save' }));

        expect(onChange).toHaveBeenCalledOnce();
        expect(onChange.mock.calls[0][0].legacy_hook.url).toBe('https://hooks.example.com/updated');
        expect(onChange.mock.calls[0][0].legacy_hook.summary_provider).toBeUndefined();
    });

    it('requires a provider when legacy summary settings are changed', async () => {
        const onChange = vi.fn();
        const legacyConfig = {
            legacy_hook: {
                kind: 'generic_webhook',
                phase: 'post_call',
                enabled: true,
                is_global: true,
                url: 'https://hooks.example.com/original',
                method: 'POST',
                generate_summary: true,
                summary_max_words: 100,
                summary_timeout_ms: 15000,
                summary_prompt: 'Summarize in {max_words} words.',
            },
        };
        render(<HTTPToolForm config={legacyConfig} onChange={onChange} phase="post_call" />);

        fireEvent.click(screen.getByRole('button', { name: 'Edit legacy_hook' }));
        fireEvent.change(screen.getByLabelText('Max Summary Words'), { target: { value: '120' } });
        await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled());
        fireEvent.click(screen.getByRole('button', { name: 'Save' }));

        expect(onChange).not.toHaveBeenCalled();
    });
});


it('offers the summary controls and failure policy for in-call HTTP tools', async () => {
    renderForm('in_call');
    fireEvent.click(screen.getByRole('button', { name: '+ Add tool' }));
    fireEvent.click(screen.getByLabelText('Generate AI Summary'));
    expect(await screen.findByLabelText('Summary Provider')).toBeInTheDocument();
    expect(screen.getByLabelText('If summary generation fails')).toBeInTheDocument();
    expect(screen.queryByText('Payload Template')).not.toBeInTheDocument();
});

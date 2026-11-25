// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import { expect, it, vi } from 'vitest';
import ProviderCredentialsCard from './ProviderCredentialsCard';
import GenericProviderForm from './GenericProviderForm';

vi.mock('axios');
vi.mock('../../../hooks/useConfirmDialog', () => ({useConfirmDialog: () => ({confirm: vi.fn()})}));

it('submits a credential only to the selected provider endpoint and field', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{}});
    vi.mocked(axios.post).mockResolvedValue({data:{}});
    render(<MemoryRouter><ProviderCredentialsCard providerKey="fixture" credentialType="api-key" label="API key" envVarFallback="DEEPGRAM_API_KEY" /></MemoryRouter>);
    expect(screen.getByText('Set up Deepgram credentials',{selector:'summary'}).closest('details')?.textContent).toContain('Project');
    fireEvent.click(await screen.findByRole('button', {name:'Upload API key'}));
    fireEvent.change(screen.getByLabelText('Paste API key'), {target:{value:'synthetic-fixture'}});
    fireEvent.click(screen.getByRole('button',{name:'Save'}));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/config/providers/fixture/credentials/api-key',{api_key:'synthetic-fixture'}));
});

it.each([
    ['openai', 'llm', 'https://api.deepseek.com/v1', 'DeepSeek'],
    ['openai', 'llm', 'https://api.openai.com/v1', 'OpenAI'],
    ['openai', 'llm', 'https://inference.example.com/v1', 'your inference endpoint'],
    ['openai', 'llm', 'https://inference.example.com/api.deepseek.com', 'your inference endpoint'],
    ['minimax', 'llm', 'https://api.minimax.io/v1', 'MiniMax'],
    ['telnyx', 'llm', 'https://api.telnyx.com/v2/ai', 'Telnyx'],
    ['google', 'stt', 'https://speech.googleapis.com/v1', 'Google Cloud Speech-to-Text'],
    ['google', 'stt', 'https://eu-speech.googleapis.com/v1', 'Google Cloud Speech-to-Text'],
    ['google', 'llm', 'https://generativelanguage.googleapis.com/v1', 'Google Gemini'],
])('shows the credential issuer for %s %s at %s, independent of the instance name', (type,capability,endpoint,title) => {
    vi.mocked(axios.get).mockResolvedValue({data:{}});
    const field = capability === 'stt' ? 'stt_base_url' : type === 'google' ? 'llm_base_url' : 'chat_base_url';
    const config = {name:'renamed_'+capability, type, capabilities:[capability], [field]:endpoint};
    render(<MemoryRouter><GenericProviderForm config={config} isNew onChange={vi.fn()}/></MemoryRouter>);
    const guide=screen.getByText('Set up '+title+' credentials',{selector:'summary'}).closest('details');
    expect(guide?.querySelectorAll('li').length).toBeGreaterThanOrEqual(4);
    if (title === 'your inference endpoint' || title === 'Google Cloud Speech-to-Text')
        expect(guide?.querySelector('a[href*="aistudio"], a[href*="platform.openai.com"]')).toBeNull();
});

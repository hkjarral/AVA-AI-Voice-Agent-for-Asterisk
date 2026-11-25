// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import { expect, it, vi } from 'vitest';
import ProviderCredentialsCard from './ProviderCredentialsCard';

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

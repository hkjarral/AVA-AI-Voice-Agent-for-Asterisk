// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import AgentSwitch from './AgentSwitch';

vi.mock('axios');
afterEach(() => { cleanup(); vi.mocked(axios.put).mockReset(); });

it('is off by default and saves through the assistant agent endpoint', async () => {
    vi.mocked(axios.get).mockResolvedValue({data: {enabled: false}});
    vi.mocked(axios.put).mockResolvedValue({data: {enabled: true}});
    render(<AgentSwitch/>);
    const toggle = await screen.findByLabelText('Use the AVA agent');
    expect(toggle).not.toBeChecked();
    expect(screen.getByText('Use the AVA agent for chat answers when it is installed and healthy.')).toBeVisible();
    expect(screen.getByRole('button', {name: 'About the AVA agent switch'})).toBeVisible();
    fireEvent.click(toggle);
    await waitFor(() => expect(axios.put).toHaveBeenCalledWith('/api/assistant/agent', {enabled: true}));
    await waitFor(() => expect(toggle).toBeChecked());
});

it('reports a failed save and is hidden when the setting cannot be read', async () => {
    vi.mocked(axios.get).mockResolvedValue({data: {enabled: true}});
    vi.mocked(axios.put).mockRejectedValue(new Error('409'));
    render(<AgentSwitch/>);
    fireEvent.click(await screen.findByLabelText('Use the AVA agent'));
    expect(await screen.findByRole('alert')).toHaveTextContent('AVA could not save this switch.');
    cleanup();
    vi.mocked(axios.get).mockRejectedValue(new Error('403'));
    const {container} = render(<AgentSwitch/>);
    await waitFor(() => expect(axios.get).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
});

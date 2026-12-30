// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import axios from 'axios';
import { beforeEach, expect, it, vi } from 'vitest';
import ApiDocsPage from './ApiDocsPage';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));
const get = vi.mocked(axios.get);
const schema = {
    paths: { '/example': {
        parameters: [],
        get: { summary: 'Read example', responses: { 200: { description: 'Success' } } },
        post: { summary: 'Create example', description: '<a href="https://example.org">external</a>' },
    } },
    components: { schemas: { ExampleItem: { type: 'object' } } },
};
beforeEach(() => { get.mockReset(); });

it('loads only the protected schema and searches read-only operations and models', async () => {
    get.mockResolvedValue({ data: schema });
    render(<ApiDocsPage />);
    expect(await screen.findByText('3 of 3 entries')).toBeVisible();
    expect(get).toHaveBeenCalledWith('/openapi.json', expect.objectContaining({ signal: expect.any(AbortSignal) }));
    fireEvent.click(screen.getByText('Create example'));
    expect(screen.queryByRole('link')).toBeNull();
    expect(screen.queryByRole('button')).toBeNull();
    const search = screen.getByRole('searchbox');
    fireEvent.change(search, { target: { value: 'get /example' } });
    expect(screen.getByText('Read example')).toBeVisible();
    expect(screen.queryByText('Create example')).toBeNull();
    fireEvent.change(search, { target: { value: 'exampleitem' } });
    expect(screen.getByText('ExampleItem')).toBeVisible();
    expect(screen.getByText('1 of 3 entries')).toBeVisible();
    expect(get).toHaveBeenCalledTimes(1);
});

it('handles access loss and invalid responses without displaying raw errors', async () => {
    get.mockRejectedValueOnce(new Error('private details')).mockResolvedValueOnce({ data: '<html>' }).mockResolvedValue({ data: schema });
    render(<ApiDocsPage />);
    expect(await screen.findByRole('alert')).not.toHaveTextContent('private details');
    fireEvent.click(screen.getByText('Retry'));
    await screen.findByRole('alert');
    fireEvent.click(screen.getByText('Retry'));
    expect(await screen.findByText('Read example')).toBeVisible();
});

it('aborts an outstanding schema request on exit', () => {
    get.mockReturnValue(new Promise(() => {}));
    const { unmount } = render(<ApiDocsPage />);
    const signal = get.mock.calls[0][1]?.signal;
    unmount();
    expect(signal?.aborted).toBe(true);
});

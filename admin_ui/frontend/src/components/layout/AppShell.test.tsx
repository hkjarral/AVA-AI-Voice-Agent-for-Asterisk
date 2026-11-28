// @vitest-environment jsdom
import { lazy, Suspense, useEffect } from 'react';
import { expect, it, vi, beforeEach } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { ConfirmDialogProvider } from '../../hooks/useConfirmDialog';
import { MemoryRouter, Routes, Route, useNavigate, Link } from 'react-router-dom';
import axios from 'axios';
import { SetupGuard } from '../../App';
import { RoutedPageBoundary } from './RoutedPageBoundary';
import AppShell from './AppShell';
vi.mock('axios');
vi.mock('../../auth/AuthContext', async () => ({
    ...(await vi.importActual<object>('../../auth/AuthContext')),
    useAuth: () => ({
        isAdmin: true,
        capabilities: ['calls.read'],
        user: { username: 'test', role: 'admin' },
    }),
}));
vi.mock('../../hooks/useTheme', () => ({ useTheme: () => ({ theme: 'system', cycleTheme: vi.fn() }) }));
function Back() {
    const navigate = useNavigate();
    return <button onClick={() => navigate(-1)}>Go back</button>;
}
const view = (start = '/') =>
    render(
        <MemoryRouter initialEntries={[start]}>
            <SetupGuard>
                <Routes>
                    <Route
                        path="/agents"
                        element={
                            <>
                                <h1>Agent fixture</h1>
                                <Back />
                            </>
                        }
                    />
                    <Route path="/" element={<h1>Home fixture</h1>} />
                </Routes>
            </SetupGuard>
        </MemoryRouter>
    );
beforeEach(() => {
    vi.mocked(axios.get).mockReset();
});
it.each(['/', '/history'])('gives %s the same full-width page container', path => {
    const view = render(<MemoryRouter initialEntries={[path]}><AppShell><p data-testid="width-fixture">Page</p></AppShell></MemoryRouter>);
    expect(screen.getByTestId('width-fixture').parentElement).toHaveClass('mx-auto', 'w-full', 'max-w-[1800px]');
    view.unmount();
});
it('keeps the same shell usable while the initial setup probe hangs, including Back', async () => {
    vi.mocked(axios.get).mockReturnValue(new Promise(() => {}));
    view();
    const nav = screen.getByRole('navigation', { name: 'Main navigation' });
    expect(screen.getByLabelText('Loading page')).toBeVisible();
    fireEvent.click(screen.getByRole('link', { name: 'Agents' }));
    expect(await screen.findByRole('heading', { name: 'Agent fixture' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Go back' }));
    expect(screen.getByLabelText('Loading page')).toBeVisible();
    expect(screen.getByRole('navigation', { name: 'Main navigation' })).toBe(nav);
});
it('allows navigation and a retry after setup status is unavailable', async () => {
    vi.mocked(axios.get).mockRejectedValue(new Error('temporary'));
    view();
    const retry = await screen.findByRole('button', { name: 'Retry' }, { timeout: 2000 });
    fireEvent.click(screen.getByRole('link', { name: 'Agents' }));
    expect(await screen.findByRole('heading', { name: 'Agent fixture' })).toBeVisible();
    fireEvent.click(screen.getByRole('button', { name: 'Go back' }));
    vi.mocked(axios.get).mockResolvedValue({ data: { configured: true } });
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByRole('heading', { name: 'Home fixture' })).toBeVisible();
    expect(retry).not.toBeInTheDocument();
});
it('contains a failed lazy chunk and resets on navigation', async () => {
    const Broken = lazy(async () => {
        throw new Error('chunk unavailable');
    });
    const pages = (
        <Routes>
            <Route path="/" element={<Broken />} />
            <Route path="/agents" element={<h1>Agent fixture</h1>} />
        </Routes>
    );
    vi.mocked(axios.get).mockResolvedValue({ data: { configured: true } });
    render(
        <MemoryRouter>
            <SetupGuard>
                <RoutedPageBoundary>
                    <Suspense>
                        <>{pages}</>
                    </Suspense>
                </RoutedPageBoundary>
            </SetupGuard>
        </MemoryRouter>
    );
    expect(await screen.findByRole('heading', { name: 'This page failed to load' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Reload' })).toBeVisible();
    fireEvent.click(screen.getByRole('link', { name: 'Agents' }));
    expect(await screen.findByRole('heading', { name: 'Agent fixture' })).toBeVisible();
});

it('keeps a healthy page boundary mounted when a different route is selected',async()=>{
    const mounted=vi.fn();
    function Marker() {useEffect(()=>{mounted();},[]);return null;}
    render(<MemoryRouter><Link to="/agents">Go to agents</Link>
        <RoutedPageBoundary><Marker/><Routes>
            <Route path="/" element={<p>Home fixture</p>}/><Route path="/agents" element={<p>Agents fixture</p>}/>
        </Routes></RoutedPageBoundary>
    </MemoryRouter>);
    fireEvent.click(screen.getByRole('link',{name:'Go to agents'}));
    await screen.findByText('Agents fixture');
    expect(mounted).toHaveBeenCalledTimes(1);
});

it('mounts AVA Bot under the single shell main landmark', async () => {
    const {default:AvaBotPage}=await import('../../pages/AvaBotPage');
    vi.mocked(axios.get).mockImplementation(async path=>({data:path==='/api/wizard/status'
        ? {configured:true}
        : {generation:0,enabled:false,channel_state:'offline',install_id:'fixture-id',core_version:'fixture'}}));
    render(<MemoryRouter initialEntries={['/ava-bot']}><SetupGuard><ConfirmDialogProvider><AvaBotPage named/></ConfirmDialogProvider></SetupGuard></MemoryRouter>);
    expect(await screen.findByRole('heading',{name:'AVA Bot'})).toBeVisible();
    expect(screen.getAllByRole('main')).toHaveLength(1);
});

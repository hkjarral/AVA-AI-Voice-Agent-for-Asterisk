// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {act, cleanup, render, screen, fireEvent, waitFor} from '@testing-library/react';
import {createMemoryRouter, Link, Outlet, RouterProvider} from 'react-router-dom';
import {afterEach,expect,it,vi} from 'vitest';
import {useSettingsForm} from '../hooks/useSettingsForm';
import {ConfirmDialogProvider} from '../hooks/useConfirmDialog';
import SettingsNavigationGuard from './SettingsNavigationGuard';

it('keeps a draft when navigation is cancelled and allows a confirmed discard', async () => {
    function Draft() {
        const form=useSettingsForm({load:async()=>'before',save:async()=>{}});
        return <><button onClick={()=>form.setValue('after')}>{form.value}</button><Link to="/next">Next</Link></>;
    }
    const router=createMemoryRouter([{element:<ConfirmDialogProvider><SettingsNavigationGuard/><Outlet/></ConfirmDialogProvider>,
        children:[{path:'/',element:<Draft/>},{path:'/next',element:<p>Other page</p>}]}]);
    render(<RouterProvider router={router}/>);
    fireEvent.click(await screen.findByRole('button',{name:'before'}));
    fireEvent.click(screen.getByRole('link',{name:'Next'}));
    const keep = await screen.findByRole('button',{name:'Keep editing'});
    await act(async () => {fireEvent.click(keep);});
    expect(screen.getByRole('button',{name:'after'})).toBeInTheDocument();
    fireEvent.click(screen.getByRole('link',{name:'Next'}));
    fireEvent.click(await screen.findByRole('button',{name:'Discard changes'}));
    expect(await screen.findByText('Other page')).toBeInTheDocument();
});

it.each([{ctrlKey:true},{metaKey:true}])('saves a dirty draft on the platform shortcut', async modifier => {
    const save=vi.fn(async()=>{});
    function Draft(){
        const form=useSettingsForm({load:async()=>1,save});
        return <button onClick={()=>form.setValue(2)}>{form.value}</button>;
    }
    render(<Draft/>);
    fireEvent.click(await screen.findByRole('button',{name:'1'}));
    fireEvent.keyDown(window,{key:'s',...modifier});
    await waitFor(()=>expect(save).toHaveBeenCalledWith(2));
});


afterEach(cleanup);

it.each(['dirty', 'saving'])('allows in-form tab and section navigation while %s', async state => {
    let finishSave!: () => void;
    const save = vi.fn(() => new Promise<void>(resolve => { finishSave = resolve; }));
    function Draft() {
        const form = useSettingsForm({initial: () => 'before', load: async () => 'before', save, preservesSectionNavigation: true});
        return <><button onClick={() => form.setValue('after')}>{form.value}</button>
            <button onClick={() => void form.save()}>Save</button>
            <Link to="?resource=one&resource=two&tab=advanced">Tab</Link>
            <Link to="?resource=one&resource=two&tab=advanced&section=audio">Section</Link>
            <Link to="?resource=one&resource=two&tab=advanced&section=audio#details">Anchor</Link></>;
    }
    const router = createMemoryRouter([{path: '/settings', element: <ConfirmDialogProvider><SettingsNavigationGuard/><Draft/></ConfirmDialogProvider>}],
        {initialEntries: ['/settings?resource=one&resource=two&tab=general']});
    render(<RouterProvider router={router}/>);
    fireEvent.click(screen.getByRole('button', {name: 'before'}));
    if (state === 'saving') fireEvent.click(screen.getByRole('button', {name: 'Save'}));
    for (const name of ['Tab', 'Section', 'Anchor']) {
        fireEvent.click(screen.getByRole('link', {name}));
        await waitFor(() => expect(router.state.location.search).toContain('tab=advanced'));
        expect(screen.queryByRole('button', {name: 'Discard changes'})).not.toBeInTheDocument();
        expect(screen.getByRole('button', {name: 'after'})).toBeInTheDocument();
    }
    expect(router.state.location.hash).toBe('#details');
    const event = new Event('beforeunload', {cancelable: true});
    window.dispatchEvent(event);
    expect(event.defaultPrevented).toBe(true);
    if (state === 'saving') await act(async () => { finishSave(); });
});

it.each(['/other?resource=one&resource=two&tab=advanced',
    '/settings?resource=changed&resource=two&tab=advanced',
    '/settings?resource=one&tab=advanced',
    '/settings?resource=one&resource=two&extra=value&tab=advanced'])('still guards navigation to %s', async target => {
    function Draft() {
        const form = useSettingsForm({initial: () => 'before', load: async () => 'before', save: async () => {}, preservesSectionNavigation: true});
        return <><button onClick={() => form.setValue('after')}>{form.value}</button><Link to={target}>Navigate</Link></>;
    }
    const router = createMemoryRouter([{path: '*', element: <ConfirmDialogProvider><SettingsNavigationGuard/><Draft/></ConfirmDialogProvider>}],
        {initialEntries: ['/settings?resource=one&resource=two&tab=general']});
    render(<RouterProvider router={router}/>);
    fireEvent.click(screen.getByRole('button', {name: 'before'}));
    fireEvent.click(screen.getByRole('link', {name: 'Navigate'}));
    expect(await screen.findByRole('button', {name: 'Keep editing'})).toBeInTheDocument();
    expect(router.state.location.search).toContain('tab=general');
});


it('blocks leaving the form during an active save without offering discard', async () => {
    let finishSave!: () => void;
    function Draft() {
        const form = useSettingsForm({initial: () => 'before', load: async () => 'before',
            save: () => new Promise<void>(resolve => { finishSave = resolve; })});
        return <><button onClick={() => void form.save()}>Save</button><Link to="/other">Leave</Link></>;
    }
    const router = createMemoryRouter([{path: '*', element: <ConfirmDialogProvider><SettingsNavigationGuard/><Draft/></ConfirmDialogProvider>}],
        {initialEntries: ['/settings']});
    render(<RouterProvider router={router}/>);
    fireEvent.click(screen.getByRole('button', {name: 'Save'}));
    fireEvent.click(screen.getByRole('link', {name: 'Leave'}));
    await waitFor(() => expect([...router.state.blockers.values()].every(blocker => blocker.state === 'unblocked')).toBe(true));
    expect(router.state.location.pathname).toBe('/settings');
    expect(screen.queryByRole('button', {name: 'Discard changes'})).not.toBeInTheDocument();
    await act(async () => { finishSave(); });
});


it.each(['dirty', 'saving'])('protects separate Tools/MCP drafts by default while %s', async state => {
    let finishSave!: () => void;
    function Draft() {
        const form = useSettingsForm({initial: () => 'before', load: async () => 'before',
            save: () => new Promise<void>(resolve => { finishSave = resolve; })});
        return <><button onClick={() => form.setValue('after')}>{form.value}</button>
            <button onClick={() => void form.save()}>Save</button><Link to="?tab=mcp">MCP</Link></>;
    }
    const router = createMemoryRouter([{path: '/tools', element: <ConfirmDialogProvider><SettingsNavigationGuard/><Draft/></ConfirmDialogProvider>}],
        {initialEntries: ['/tools?tab=catalog']});
    render(<RouterProvider router={router}/>);
    fireEvent.click(screen.getByRole('button', {name: 'before'}));
    if (state === 'saving') fireEvent.click(screen.getByRole('button', {name: 'Save'}));
    fireEvent.click(screen.getByRole('link', {name: 'MCP'}));
    if (state === 'dirty') expect(await screen.findByRole('button', {name: 'Keep editing'})).toBeInTheDocument();
    else {
        await waitFor(() => expect([...router.state.blockers.values()].every(blocker => blocker.state === 'unblocked')).toBe(true));
        expect(screen.queryByRole('button', {name: 'Discard changes'})).not.toBeInTheDocument();
        await act(async () => { finishSave(); });
    }
    expect(router.state.location.search).toBe('?tab=catalog');
});


it('requires every pending draft to preserve section navigation', async () => {
    function Draft() {
        const first = useSettingsForm({initial: () => 'before', load: async () => 'before', save: async () => {}, preservesSectionNavigation: true});
        const second = useSettingsForm({initial: () => 'before', load: async () => 'before', save: async () => {}});
        return <><button onClick={() => { first.setValue('after'); second.setValue('after'); }}>Edit both</button><Link to="?tab=advanced">Tab</Link></>;
    }
    const router = createMemoryRouter([{path: '/settings', element: <ConfirmDialogProvider><SettingsNavigationGuard/><Draft/></ConfirmDialogProvider>}],
        {initialEntries: ['/settings?tab=general']});
    render(<RouterProvider router={router}/>);
    fireEvent.click(screen.getByRole('button', {name: 'Edit both'}));
    fireEvent.click(screen.getByRole('link', {name: 'Tab'}));
    expect(await screen.findByRole('button', {name: 'Keep editing'})).toBeInTheDocument();
    expect(router.state.location.search).toBe('?tab=general');
});

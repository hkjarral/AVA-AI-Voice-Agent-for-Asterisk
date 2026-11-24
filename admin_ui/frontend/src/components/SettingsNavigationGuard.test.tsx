// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {act, render, screen, fireEvent, waitFor} from '@testing-library/react';
import {createMemoryRouter, Link, Outlet, RouterProvider} from 'react-router-dom';
import {expect,it,vi} from 'vitest';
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

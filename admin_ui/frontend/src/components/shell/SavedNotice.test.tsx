// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {act, cleanup, fireEvent, render, screen} from '@testing-library/react';
import {MemoryRouter, useLocation} from 'react-router-dom';
import {afterEach, expect, it, vi} from 'vitest';
import {toast} from 'sonner';
import {SettingsPage} from './SettingsPage';
import {SaveBar} from '../ui/SaveBar';
import type {SaveResult} from '../../hooks/useSettingsForm';

afterEach(()=>{toast.dismiss();cleanup();vi.useRealTimers();});
function Location() {const location=useLocation();return <span data-testid="saved-route">{location.pathname+location.search}</span>;}
function Fixture({result,dirty=false,error,saving=false}:{result?:SaveResult;dirty?:boolean;error?:Error;saving?:boolean}) {
 return <MemoryRouter><Location/><SettingsPage back={{to:'/agents',label:'Back'}} eyebrow="Agent settings" name="Desk" onSave={()=>{}} tabs={[]} actions={<SaveBar dirty={dirty} saving={saving} lastResult={result} error={error} applyHint="Applies to new calls" onSave={()=>{}} onReset={()=>{}}/>}><p>Editor</p></SettingsPage></MemoryRouter>;
}
it('moves a new confirmed receipt into a six-second polite toast with a history link and close button', async()=>{
 vi.useFakeTimers();
 const view=render(<Fixture/>);
 expect(screen.queryByText('Applies to new calls')).toBeNull();
 view.rerender(<Fixture result={{revision:7}}/>);
 await act(async()=>{vi.advanceTimersByTime(50);});
 const status=screen.getByRole('status');
 expect(status).toHaveAttribute('aria-live','polite');
 expect(status).toHaveTextContent('Saved · Applies to new calls');
 expect(screen.getByRole('link',{name:'Recorded in Change History'})).toHaveAttribute('href','/changes?rev=7');
 expect(status).toHaveTextContent('Applies to new calls');
 expect(screen.getByRole('button',{name:'Close notification'})).toBeVisible();
 expect(screen.getByRole('button',{name:'Save Changes'})).toBeDisabled();
 fireEvent.click(screen.getByRole('link',{name:'Recorded in Change History'}));
 expect(screen.getByTestId('saved-route')).toHaveTextContent('/changes?rev=7');
 await act(async()=>{vi.advanceTimersByTime(6500);});
 expect(screen.queryByText(/^Saved/)).toBeNull();
});
it('keeps failed and dirty edits actionable without creating a saved notice',async()=>{
 vi.useFakeTimers();
 render(<Fixture result={{revision:8}} dirty error={new Error('Could not save')}/>);
 await act(async()=>{vi.advanceTimersByTime(50);});
 expect(screen.getByRole('alert')).toHaveTextContent('Could not save');
 expect(screen.getByRole('button',{name:'Save Changes'})).toBeEnabled();
 expect(screen.getByRole('button',{name:'Reset'})).toBeVisible();
 const header=screen.getByRole('heading',{name:'Desk'}).parentElement!.parentElement!;
 expect(header).toContainElement(screen.getByRole('button',{name:'Save Changes'}));
 expect(header).not.toContainElement(screen.getByRole('button',{name:'Reset'}));
 expect(screen.queryByText(/^Saved/)).toBeNull();
});
it('waits for the save to finish before showing a receipt that arrived during saving',async()=>{
 vi.useFakeTimers();
 const view=render(<Fixture saving/>);
 const result={revision:19};
 view.rerender(<Fixture saving result={result}/>);
 expect(screen.queryByText(/^Saved/)).toBeNull();
 view.rerender(<Fixture result={result}/>);
 await act(async()=>{vi.advanceTimersByTime(50);});
 expect(screen.getByRole('link',{name:'Recorded in Change History'})).toHaveAttribute('href','/changes?rev=19');
});
it('shows a confirmed creation receipt when a settings page uses its own create action',async()=>{
 vi.useFakeTimers();
 const page=(result?:SaveResult)=><MemoryRouter><SettingsPage back={{to:'/agents',label:'Back'}} eyebrow="Agent settings" name="Create agent" onSave={()=>{}} tabs={[]} savedResult={result} actions={<button>Create agent</button>}><p>Create fields</p></SettingsPage></MemoryRouter>;
 const view=render(page());
 view.rerender(page({revision:12}));
 await act(async()=>{vi.advanceTimersByTime(50);});
 expect(screen.getByRole('link',{name:'Recorded in Change History'})).toHaveAttribute('href','/changes?rev=12');
 expect(screen.getByRole('button',{name:'Create agent'})).toBeVisible();
});
it('does not replay a historical receipt and allows closing a new notice',async()=>{
 vi.useFakeTimers();
 const previous={revision:8};
 const view=render(<Fixture result={previous}/>);
 expect(screen.queryByText(/^Saved/)).toBeNull();
 view.rerender(<Fixture result={{history:'unavailable'}}/>);
 await act(async()=>{vi.advanceTimersByTime(50);});
 expect(screen.getByText('Saved · History could not be recorded · Applies to new calls')).toBeVisible();
 expect(screen.queryByRole('link',{name:'Recorded in Change History'})).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'Close notification'}));
 await act(async()=>{vi.advanceTimersByTime(50);});
 await act(async()=>{vi.advanceTimersByTime(500);});
 expect(screen.queryByText(/^Saved/)).toBeNull();
});

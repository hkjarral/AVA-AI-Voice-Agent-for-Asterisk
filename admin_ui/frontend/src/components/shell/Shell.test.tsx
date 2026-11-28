// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { PageHeader } from '../ui/PageHeader';
import { CardRow } from './CardRow';
import { TabStrip } from './TabStrip';
import { SectionChips } from './SectionChips';
import { SettingsPage } from './SettingsPage';
import { ConfirmDialogProvider, useConfirmDialog } from '../../hooks/useConfirmDialog';

function Location() { const location = useLocation(); return <output>{location.search}</output>; }
it('renders readiness facts and actions alongside the page title', () => {
 render(<PageHeader title="Providers" readiness={{label:'Ready', facts:['2 available'], help:'Availability from the last check.'}} actions={<button>Refresh</button>}/>);
 expect(screen.getByText('2 available')).toBeVisible();
 expect(screen.getByRole('button', {name:'Refresh'})).toBeVisible();
});
it('keeps shared headings in sentence case and figures aligned without heavy font weights', () => {
 const view = render(<><PageHeader eyebrow="Voice workspace" title="Dashboard"/><CardRow cards={[{id:'calls',label:'Calls',help:'Recorded calls.',figures:[{value:12,caption:'Recorded',help:'Recorded calls.'}]}]}/></>);
 expect(screen.getByText('Voice workspace')).not.toHaveClass('uppercase', 'tracking-wider');
 expect(screen.getByRole('heading',{name:'Dashboard'})).toHaveClass('font-semibold');
 expect(screen.getByText('12')).toHaveClass('tabular-nums');
 expect(view.container.querySelector('.font-bold, .font-extrabold, .text-\\[10px\\]')).toBeNull();
});
it('renders four metric cards with accessible help for every figure', () => {
 render(<CardRow cards={['Calls','Outcomes','Quality','Agents'].map(label=>({id:label,label,help:`About ${label}`,figures:[{value:2,caption:'Active',help:'Currently active.'}]}))}/>);
 expect(screen.getAllByRole('article')).toHaveLength(4);
 expect(screen.getAllByRole('button', {name:/About|Active help/})).toHaveLength(8);
});
it('places custom summary content before figures and skips an empty figure row', () => {
 render(<CardRow cards={[{id:'quality',label:'Quality',help:'Recorded conversations.',beforeFigures:<p>Who hung up</p>,figures:[{value:9,caption:'Exchanges',help:'Median exchanges.'}]},{id:'empty',label:'Empty',help:'No figures.',figures:[],content:<p>Not measured yet</p>}]}/>);
 const summary=screen.getByText('Who hung up');
 expect(summary.compareDocumentPosition(screen.getByText('9')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
 expect(screen.getByRole('region',{name:'Empty'}).querySelector('.mt-3')).toBeNull();
});
it('syncs tabs with the URL, preserving other parameters and browser navigation', () => {
 render(<MemoryRouter initialEntries={['/?filter=ready&tab=second']}><TabStrip tabs={[{id:'first',label:'First'},{id:'second',label:'Second'}]}/><Location/></MemoryRouter>);
 expect(screen.getByRole('tab',{name:'Second'})).toHaveAttribute('aria-selected','true');
 fireEvent.keyDown(screen.getByRole('tab',{name:'Second'}),{key:'Home'});
 expect(screen.getByRole('tab',{name:'First'})).toHaveFocus();
 expect(screen.getByText('?filter=ready&tab=first')).toBeVisible();
});
it('scrolls to a section and marks the selected chip', () => {
 const scroll=vi.fn();
 render(<><SectionChips sections={[{id:'audio',label:'Audio'},{id:'voice',label:'Voice'}]}/><section id="audio"/><section id="voice"/></>);
 document.getElementById('voice')!.scrollIntoView=scroll;
 fireEvent.click(screen.getByRole('button',{name:'Voice'}));
 expect(scroll).toHaveBeenCalled();
 expect(screen.getByRole('button',{name:'Voice'})).toHaveAttribute('aria-current','location');
 expect(document.getElementById('voice')).toHaveClass('scroll-mt-24');
});
it('renders a settings template without changing save authority', () => {
 const save=vi.fn();
 render(<MemoryRouter><SettingsPage back={{to:'/providers',label:'Providers'}} eyebrow="Provider settings" name="Voice" onSave={save} tabs={[{id:'settings',label:'Settings'}]}><section>Configuration</section></SettingsPage></MemoryRouter>);
 expect(screen.getByRole('link',{name:/Providers/})).toHaveAttribute('href','/providers');
 expect(screen.getByText('Provider settings')).toBeVisible();
 expect(screen.getByText('Changes apply to new calls after saving.')).toBeVisible();
 expect(save).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole('button',{name:'Save'})); expect(save).toHaveBeenCalledOnce();
});
function Restart() { const {confirm}=useConfirmDialog(); return <button onClick={()=>void confirm({title:'Restart Admin',description:'Admin will be unavailable.',impact:{containers:['Admin'],callsInProgress:2,downtime:'About 30 seconds'}})}>Restart</button>; }
it('shows operation impact and calls in progress without confirming automatically', () => {
 render(<ConfirmDialogProvider><Restart/></ConfirmDialogProvider>);
 fireEvent.click(screen.getByRole('button',{name:'Restart'}));
 expect(screen.getByText('Calls in progress')).toBeVisible();
 expect(screen.getByText('2')).toHaveClass('text-destructive');
 expect(screen.getByText('About 30 seconds')).toBeVisible();
 expect(screen.getByRole('button',{name:'Cancel'})).toBeVisible();
});

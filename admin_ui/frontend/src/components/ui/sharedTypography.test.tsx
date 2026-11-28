// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { Bell } from 'lucide-react';
import { StatTile } from './StatTile';
import { DataTable } from './DataTable';
import { Button } from './Button';
import { Field } from './Field';
import { IconButton } from './IconButton';
import { FormInput, FormLabel } from './FormComponents';
import { CardRow } from '../shell/CardRow';
import { TextInput } from './TextInput';
import { YamlErrorBanner } from './YamlErrorBanner';
import { PromptToolHighlight } from './PromptToolHighlight';
import ComboboxInput from './ComboboxInput';
import ErrorPanel from './ErrorPanel';
import { FullscreenPanel } from './FullscreenPanel';

it('uses moderate headings, tabular figures and a 4px spacing grid in shared controls', () => {
 const view = render(<><StatTile label="Calls" value={1025} hint="Last 24 hours · 9 calls"/><DataTable columns={[{key:'duration',header:'Duration'}]} rows={[{duration:'0.8 s'}]} empty="No calls"/>
  <Button>Save</Button><Field label="Agent"><input/></Field><IconButton icon={Bell} size="sm" label="Notices"/><FormLabel>Provider</FormLabel><FormInput label="Timeout" type="number" defaultValue={15}/>
  <CardRow cards={[{id:'period',label:'Period',help:'Recorded period.',figures:[],subLabel:'Last 7 days',note:'2 measured calls'}]}/></>);
 expect(screen.getByText('1025')).toHaveClass('tabular-nums', 'font-semibold');
 expect(screen.getByText('Last 24 hours · 9 calls')).toHaveClass('tabular-nums');
 expect(screen.getByText('Last 7 days')).toHaveClass('tabular-nums');
 expect(screen.getByText('2 measured calls')).toHaveClass('tabular-nums');
 expect(screen.getByLabelText('Timeout').parentElement).toHaveClass('tabular-nums');
 // Column headers follow the mocks' small uppercase header style (owner item 13), at a moderate weight.
 expect(screen.getByRole('columnheader')).toHaveClass('uppercase', 'font-medium');
 expect(screen.getByRole('cell')).toHaveClass('tabular-nums', 'py-3');
 expect(screen.getByRole('button',{name:'Save'})).toHaveClass('py-2');
 expect(screen.getByRole('button',{name:'Notices'})).toHaveClass('p-1');
 expect(view.container.querySelector('.font-bold, .font-extrabold, .space-y-1\\.5, .gap-1\\.5, .mb-1\\.5')).toBeNull();
});
it('keeps existing shared diagnostics and editors on the same figure and spacing rules',()=>{
 const view=render(<><TextInput type="time" aria-label="Start time" defaultValue="13:05"/>
  <YamlErrorBanner error={{line:12,column:4}}/><PromptToolHighlight value="Use weather tool" onChange={()=>{}} knownNames={['weather']} statusMap={{weather:'context'}}/>
  <ComboboxInput value="" placeholder="Choose provider" suggestions={['Local']} onChange={()=>{}}/><ErrorPanel message="Connection unavailable"/>
  <FullscreenPanel title="Details">Call details</FullscreenPanel></>);
 fireEvent.focus(screen.getByPlaceholderText('Choose provider'));
 expect(screen.getByLabelText('Start time')).toHaveClass('tabular-nums');
 expect(screen.getByText('Location:').parentElement).toHaveClass('tabular-nums');
 expect(screen.getByText('How to fix:')).toHaveClass('font-semibold');
 expect(screen.getByText('Local')).toHaveClass('py-2');
 expect(screen.getByRole('button',{name:'Fullscreen'})).toHaveClass('p-2');
 expect(view.container.querySelector('.gap-1\\.5, .py-1\\.5, .p-1\\.5, .mt-0\\.5')).toBeNull();
});

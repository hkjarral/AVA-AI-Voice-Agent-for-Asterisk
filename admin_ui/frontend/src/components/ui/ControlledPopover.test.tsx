// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {useState} from 'react';
import {fireEvent, render, screen} from '@testing-library/react';
import {expect, it, vi} from 'vitest';
import {ControlledPopover} from './ControlledPopover';
function Fixture() {
 const [open,setOpen]=useState(false);
 return <><ControlledPopover open={open} onOpenChange={setOpen} label="Example notices" trigger={<span>Open notices</span>}><button onClick={()=>setOpen(false)}>Close</button></ControlledPopover><button>Outside</button></>;
}
it('exposes its controlled relationship, dismisses on Escape/outside click and returns focus',()=>{
 render(<Fixture/>);
 const trigger=screen.getByRole('button',{name:'Example notices'});
 fireEvent.click(trigger);
 const panel=screen.getByRole('dialog',{name:'Example notices'});
 expect(trigger).toHaveAttribute('aria-expanded','true');
 expect(trigger).toHaveAttribute('aria-controls',panel.id);
 expect(panel).toHaveFocus();
 fireEvent.keyDown(panel,{key:'Escape'});
 expect(screen.queryByRole('dialog')).toBeNull();
 expect(trigger).toHaveFocus();
 fireEvent.click(trigger);
 fireEvent.pointerDown(screen.getByRole('button',{name:'Outside'}));
 expect(screen.queryByRole('dialog')).toBeNull();
 expect(trigger).toHaveFocus();
});
it('keeps a popup opened near a narrow viewport edge inside the viewport',()=>{
 const width=vi.spyOn(window,'innerWidth','get').mockReturnValue(320);
 const bounds=vi.spyOn(HTMLElement.prototype,'getBoundingClientRect').mockImplementation(()=>({left:140,right:172,top:0,bottom:32,width:32,height:32,x:140,y:0,toJSON:()=>({})}));
 const panelWidth=vi.spyOn(HTMLElement.prototype,'offsetWidth','get').mockReturnValue(288);
 try {
  render(<Fixture/>);
  fireEvent.click(screen.getByRole('button',{name:'Example notices'}));
  expect(screen.getByRole('dialog',{name:'Example notices'})).toHaveStyle({left:'-124px',right:'auto'});
 } finally {width.mockRestore();bounds.mockRestore();panelWidth.mockRestore();}
});

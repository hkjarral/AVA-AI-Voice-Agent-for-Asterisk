// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { lazy, Suspense, useState } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useNavigate } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { HashScroll } from './HashScroll';
const original=Object.getOwnPropertyDescriptor(HTMLElement.prototype,'scrollIntoView');
afterEach(()=>{if(original)Object.defineProperty(HTMLElement.prototype,'scrollIntoView',original);else delete (HTMLElement.prototype as Partial<HTMLElement>).scrollIntoView;});
function Navigation(){const navigate=useNavigate();return <button onClick={()=>navigate('/other')}>Leave page</button>;}
function DelayedSection(){const [ready,setReady]=useState(false);return <><button onClick={()=>setReady(true)}>Mount section</button>{ready&&<section id="barge-in">Barge-in controls</section>}</>;}
function spyScroll(){const scroll=vi.fn();Object.defineProperty(HTMLElement.prototype,'scrollIntoView',{value:scroll,configurable:true});return scroll;}
it('scrolls after the lazy destination commits, not while its fallback is mounted',async()=>{
 const scroll=spyScroll();let complete!:(value:{default:()=>React.JSX.Element})=>void;
 const Page=lazy(()=>new Promise<{default:()=>React.JSX.Element}>(resolve=>{complete=resolve;}));
 render(<MemoryRouter initialEntries={['/vad#barge-in']}><Suspense fallback={<p>Loading target</p>}><HashScroll/><Routes><Route path="/vad" element={<Page/>}/></Routes></Suspense></MemoryRouter>);
 expect(screen.getByText('Loading target')).toBeVisible();expect(scroll).not.toHaveBeenCalled();
 await act(async()=>{complete({default:()=> <section id="barge-in">Barge-in controls</section>});});
 await screen.findByText('Barge-in controls');
 expect(scroll).toHaveBeenCalledExactlyOnceWith({block:'start'});
 expect(scroll.mock.instances[0]).toBe(screen.getByText('Barge-in controls'));
});
it('observes a section mounted after the page and disconnects after one scroll',async()=>{
 const scroll=spyScroll();
 render(<MemoryRouter initialEntries={['/vad#barge-in']}><HashScroll/><DelayedSection/></MemoryRouter>);
 expect(scroll).not.toHaveBeenCalled();fireEvent.click(screen.getByRole('button',{name:'Mount section'}));
 await waitFor(()=>expect(scroll).toHaveBeenCalledTimes(1));
 await act(async()=>{document.body.appendChild(document.createElement('aside'));});
 expect(scroll).toHaveBeenCalledTimes(1);
});
it('cancels a missing section observer on navigation without scrolling the next page',async()=>{
 const scroll=spyScroll();
 render(<MemoryRouter initialEntries={['/vad#barge-in']}><Navigation/><HashScroll/><Routes><Route path="/vad" element={<p>Pending target</p>}/><Route path="/other" element={<section id="barge-in">Different page</section>}/></Routes></MemoryRouter>);
 expect(scroll).not.toHaveBeenCalled();fireEvent.click(screen.getByRole('button',{name:'Leave page'}));
 await screen.findByText('Different page');await act(async()=>{});expect(scroll).not.toHaveBeenCalled();
});
it('disconnects a pending observer on unmount and ignores malformed fragments',async()=>{
 const scroll=spyScroll();const view=render(<MemoryRouter initialEntries={['/vad#missing']}><HashScroll/></MemoryRouter>);
 view.unmount();await act(async()=>{const target=document.createElement('section');target.id='missing';document.body.appendChild(target);});expect(scroll).not.toHaveBeenCalled();
 render(<MemoryRouter initialEntries={['/vad#%E0%A4%A']}><HashScroll/></MemoryRouter>);expect(scroll).not.toHaveBeenCalled();
});

it('decodes an encoded fragment safely and scrolls to its literal section ID',()=>{
 const scroll=spyScroll();
 render(<MemoryRouter initialEntries={['/vad#barge%20in']}><HashScroll/><section id="barge in">Encoded section</section></MemoryRouter>);
 expect(scroll).toHaveBeenCalledExactlyOnceWith({block:'start'});
 expect(scroll.mock.instances[0]).toBe(screen.getByText('Encoded section'));
});

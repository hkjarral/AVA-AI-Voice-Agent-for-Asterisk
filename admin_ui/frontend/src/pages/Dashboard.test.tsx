// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { useEffect } from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import Dashboard from './Dashboard';
vi.mock('./home/Home',()=>({default:()=> <p>Overview fixture</p>}));
vi.mock('./DashboardTopology',()=>({default:()=> <p>Topology fixture</p>}));
const lifetime = vi.hoisted(() => ({starts: 0, stops: 0}));
vi.mock('../hooks/useLiveStatus', () => ({useLiveStatus: () => {
 useEffect(() => { lifetime.starts++; return () => { lifetime.stops++; }; }, []);
 return {snapshot:null,loading:true,connected:false,mode:'idle',error:null,isStale:true};
}}));
it('keeps legacy topology links in one shared Dashboard shell',async()=>{
 const {unmount} = render(<MemoryRouter initialEntries={['/?view=topology']}><Dashboard/></MemoryRouter>);
 expect(screen.getByRole('heading',{name:'Dashboard'})).toBeVisible();expect(await screen.findByText('Topology fixture')).toBeVisible();expect(lifetime.starts).toBe(1);expect(lifetime.stops).toBe(0);
 expect(screen.getByRole('link',{name:'Live Topology'})).toHaveAttribute('aria-current','page');
 fireEvent.click(screen.getByRole('link',{name:'Overview'}));expect(await screen.findByText('Overview fixture')).toBeVisible();expect(screen.getByRole('link',{name:'Overview'})).toHaveAttribute('aria-current','page');expect(screen.getByRole('link',{name:'Live Topology'})).toHaveAttribute('href','/?view=topology');expect(lifetime.starts).toBe(1);expect(lifetime.stops).toBe(0);
 fireEvent.click(screen.getByRole('link',{name:'Live Topology'}));expect(await screen.findByText('Topology fixture')).toBeVisible();
 fireEvent.click(screen.getByRole('link',{name:'Overview'}));expect(await screen.findByText('Overview fixture')).toBeVisible();
 expect(lifetime.starts).toBe(1);expect(lifetime.stops).toBe(0);
 unmount();expect(lifetime.stops).toBe(1);
});

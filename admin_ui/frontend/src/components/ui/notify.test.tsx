// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {act, cleanup, fireEvent, screen} from '@testing-library/react';
import {toast} from 'sonner';
import {afterEach, beforeEach, expect, it, vi} from 'vitest';
import {clearActivity, getActivity, markActivitySeen, notify, setNotifyNavigator, subscribeActivity} from './notify';

beforeEach(()=>{clearActivity();});
afterEach(()=>{toast.dismiss();cleanup();setNotifyNavigator(null);vi.useRealTimers();});

it('shows a polite success toast that closes after six seconds and is not recorded by default', async()=>{
 vi.useFakeTimers();
 act(()=>{notify('success','Connection works');});
 await act(async()=>{vi.advanceTimersByTime(50);});
 const status=screen.getByRole('status');
 expect(status).toHaveAttribute('aria-live','polite');
 expect(status).toHaveTextContent('Connection works');
 expect(screen.getByRole('button',{name:'Close notification'})).toBeVisible();
 expect(getActivity().entries).toEqual([]);
 await act(async()=>{vi.advanceTimersByTime(6500);});
 expect(screen.queryByText('Connection works')).toBeNull();
});

it('keeps an assertive error until closed and records it newest first with its link', async()=>{
 vi.useFakeTimers();
 act(()=>{notify('info','Restart started',{record:true});notify('error','Could not restart',{href:'/logs',hrefLabel:'Open logs'});});
 await act(async()=>{vi.advanceTimersByTime(50);});
 const alert=screen.getByRole('alert');
 expect(alert).toHaveAttribute('aria-live','assertive');
 expect(screen.getByRole('link',{name:'Open logs'})).toHaveAttribute('href','/logs');
 await act(async()=>{vi.advanceTimersByTime(60000);});
 expect(screen.getByText('Could not restart')).toBeVisible();
 const {entries,unseen}=getActivity();
 expect(entries.map(entry=>[entry.kind,entry.message,entry.href])).toEqual([['error','Could not restart','/logs'],['info','Restart started',undefined]]);
 expect(unseen).toBe(2);
 expect(typeof entries[0].at).toBe('number');
 fireEvent.click(screen.getByRole('button',{name:'Close notification'}));
 await act(async()=>{vi.advanceTimersByTime(50);});
 await act(async()=>{vi.advanceTimersByTime(500);});
 expect(screen.queryByText('Could not restart')).toBeNull();
});

it('keeps the last twenty entries, notifies subscribers and clears unseen', ()=>{
 const listener=vi.fn();
 const stop=subscribeActivity(listener);
 for (let index=0;index<25;index++) notify('error',`Failure ${index}`);
 expect(getActivity().entries).toHaveLength(20);
 expect(getActivity().entries[0].message).toBe('Failure 24');
 expect(getActivity().unseen).toBe(20);
 markActivitySeen();
 expect(getActivity().unseen).toBe(0);
 expect(listener).toHaveBeenCalledTimes(26);
 stop();
 notify('error','Later',{record:false});
 expect(listener).toHaveBeenCalledTimes(26);
 expect(getActivity().entries[0].message).toBe('Failure 24');
});

it('routes link clicks through the registered app navigator', async()=>{
 vi.useFakeTimers();
 const go=vi.fn();
 setNotifyNavigator(go);
 act(()=>{notify('success','Saved',{href:'/changes?rev=7',hrefLabel:'Recorded in Change History'});});
 await act(async()=>{vi.advanceTimersByTime(50);});
 fireEvent.click(screen.getByRole('link',{name:'Recorded in Change History'}));
 expect(go).toHaveBeenCalledWith('/changes?rev=7');
});

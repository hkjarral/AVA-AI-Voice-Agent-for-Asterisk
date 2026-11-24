// @vitest-environment jsdom
import { act, renderHook, waitFor } from '@testing-library/react';
import { describe,expect,it,vi } from 'vitest';
import {useSettingsForm} from './useSettingsForm';

describe('shared settings draft', () => {
    it('tracks edit, revert, reset, failed save and an acknowledged revision', async () => {
        const load = vi.fn().mockResolvedValue({volume:1});
        const save = vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValue({revision:14});
        const form = renderHook(() => useSettingsForm({load,save}));
        await waitFor(() => expect(form.result.current.value).toEqual({volume:1}));
        act(() => form.result.current.setValue({volume:2}));
        expect(form.result.current.dirty).toBe(true);
        act(() => form.result.current.setValue({volume:1}));
        expect(form.result.current.dirty).toBe(false);
        act(() => form.result.current.setValue({volume:2}));
        await act(async () => {await form.result.current.save();});
        expect(form.result.current.error).toBeTruthy();
        expect(form.result.current.dirty).toBe(true);
        await act(async () => {await form.result.current.save();});
        expect(save).toHaveBeenLastCalledWith({volume:2});
        expect(form.result.current.lastResult?.revision).toBe(14);
        expect(form.result.current.dirty).toBe(false);
        act(() => {form.result.current.setValue({volume:7});});
        act(() => {form.result.current.reset();});
        expect(form.result.current.value).toEqual({volume:2});
    });
    it('submits once and retains edits made while the server is saving', async () => {
        let finish!: () => void;
        const save = vi.fn(() => new Promise<void>(resolve => { finish=resolve; }));
        const form = renderHook(() => useSettingsForm({load:async()=>1,save}));
        await waitFor(() => expect(form.result.current.value).toBe(1));
        act(() => form.result.current.setValue(2));
        act(() => {void form.result.current.save(); void form.result.current.save();});
        act(() => form.result.current.setValue(3));
        await act(async () => finish());
        expect(save).toHaveBeenCalledTimes(1);
        expect(form.result.current.value).toBe(3);
        expect(form.result.current.dirty).toBe(true);
    });
});

it('preserves a cached draft on mount and checks validation before keyboard submission', async()=>{
    const load=vi.fn(async()=>({value:0}));
    const save=vi.fn(async()=>{});
    const form=renderHook(()=>useSettingsForm({load,save,initial:()=>({value:1}),canSave:v=>v.value>0}));
    expect(form.result.current.value).toEqual({value:1});
    expect(load).not.toHaveBeenCalled();
    act(()=>form.result.current.setValue({value:-1}));
    await act(async()=>{await form.result.current.save();});
    expect(save).not.toHaveBeenCalled();
    expect(form.result.current.dirty).toBe(true);
});

it('retains edits after declined confirmation and uses the accepted representation after success', async()=>{
    const initial={entry:'masked'};
    const beforeSave=vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    const save=vi.fn(async()=>({revision:5}));
    const form=renderHook(()=>useSettingsForm({load:async()=>initial,save,beforeSave,acceptedValue:()=>initial}));
    await waitFor(()=>expect(form.result.current.value).toEqual(initial));
    act(()=>form.result.current.setValue({entry:'fixture replacement'}));
    await act(async()=>{await form.result.current.save();});
    expect(form.result.current.dirty).toBe(true);
    expect(save).not.toHaveBeenCalled();
    await act(async()=>{await form.result.current.save();});
    expect(form.result.current.value).toEqual(initial);
    expect(form.result.current.dirty).toBe(false);
    expect(form.result.current.lastResult?.revision).toBe(5);
});

it('adopts the selected resource as the baseline before a delayed load completes', async()=>{
    let complete!: (s:string)=>void;
    const form=renderHook(()=>useSettingsForm({load:()=>new Promise<string>(r=>{complete=r;}),save:async()=>{}}));
    act(()=>form.result.current.begin('new selection'));
    await act(async()=>complete('older selection'));
    expect(form.result.current.value).toBe('new selection');
    expect(form.result.current.dirty).toBe(false);
    expect(form.result.current.loading).toBe(false);
});

it('keeps an earlier rejected write out of the newly selected editor', async () => {
    let reject!: (err:Error)=>void;
    const form=renderHook(()=>useSettingsForm({initial:()=> 'first',load:async()=> 'first',
        save:()=>new Promise<void>((_,fail)=>{reject=fail;})}));
    act(()=>form.result.current.setValue('changed'));
    let saving!:Promise<unknown>;
    act(()=>{saving=form.result.current.save();});
    act(()=>form.result.current.begin('another record'));
    await act(async()=>{reject(new Error('Earlier write failed'));await saving;});
    expect(form.result.current.value).toBe('another record');
    expect(form.result.current.error).toBeNull();
});

it('shows a plain save error for an HTTP failure and keeps the draft available for retry', async () => {
    const { AxiosError } = await import('axios');
    const save = vi.fn().mockRejectedValue(new AxiosError('Request failed with status code 503'));
    const form = renderHook(() => useSettingsForm({ load: async () => 1, save }));
    await waitFor(() => expect(form.result.current.value).toBe(1));
    act(() => form.result.current.setValue(2));
    await act(async () => { await form.result.current.save(); });
    expect(form.result.current.error).toEqual(new Error('Could not save settings. Check the connection and try again.'));
    expect(form.result.current.value).toBe(2);
    expect(form.result.current.dirty).toBe(true);
});

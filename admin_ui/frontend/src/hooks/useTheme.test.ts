// @vitest-environment jsdom
import { renderHook, act } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { useTheme } from './useTheme';
beforeEach(()=>{localStorage.clear();document.documentElement.classList.remove('dark');vi.stubGlobal('matchMedia',()=>({matches:true,addEventListener:vi.fn(),removeEventListener:vi.fn()}));});
it('defaults to light even when the system uses dark and preserves an explicit preference',()=>{
 const first=renderHook(()=>useTheme());expect(first.result.current.theme).toBe('light');expect(document.documentElement.classList.contains('dark')).toBe(false);
 act(()=>first.result.current.setTheme('dark'));first.unmount();
 const next=renderHook(()=>useTheme());expect(next.result.current.theme).toBe('dark');expect(document.documentElement.classList.contains('dark')).toBe(true);
});

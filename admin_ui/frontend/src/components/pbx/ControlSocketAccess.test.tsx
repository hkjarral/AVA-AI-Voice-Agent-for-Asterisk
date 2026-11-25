// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {render, screen} from '@testing-library/react';
import {describe, expect, it} from 'vitest';
import {ControlSocketAccess} from './ControlSocketAccess';

describe('local Asterisk access', ()=>{
    it('reports the effective helper identity only after a successful read', ()=>{
        const {rerender}=render(<ControlSocketAccess result={{reason:'target_not_writable',version:'20.0.0',socket_uid:991,socket_gid:992,socket_mode:0o750}}/>);
        expect(screen.getByText(/user ID 991 and group ID 992/)).toBeVisible();
        rerender(<ControlSocketAccess result={{reason:'socket_unverified',socket_uid:991,socket_gid:992,socket_mode:0o750}}/>);
        expect(screen.queryByText(/Asterisk answered/)).toBeNull();
        expect(screen.getByText(/did not answer/)).toBeVisible();
    });
    it('gives different next steps for a missing socket and a separate PBX', ()=>{
        const {rerender}=render(<ControlSocketAccess result={{reason:'socket_unavailable'}}/>);
        expect(screen.getByText(/test -S/)).toBeVisible();
        rerender(<ControlSocketAccess result={{reason:'remote_host'}}/>);
        expect(screen.getByText(/another host/)).toBeVisible();
        expect(screen.queryByText(/test -S/)).toBeNull();
    });
});

// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent, render, screen, waitFor} from '@testing-library/react';
import {MemoryRouter, Route, Routes} from 'react-router-dom';
import axios from 'axios';
import {afterEach, expect, it, vi} from 'vitest';
import {AuthProvider} from './AuthContext';
import {RequireAuth} from './RequireAuth';
import Sidebar from '../components/layout/Sidebar';
import LoginPage from '../pages/LoginPage';

const oldPassword = 'fixture-current-pass';
const newPassword = 'fixture-replacement-pass';

function showSession(isRecovery: boolean, mandatory: boolean) {
    let rotated = false;
    const username = isRecovery ? 'host-operator' : 'named-operator';
    localStorage.setItem('token','fixture-old-session');
    vi.spyOn(axios,'get').mockImplementation(async url => {
        if (url !== '/api/auth/me') throw new Error('Unexpected test read');
        return {data:{username,role:'admin',capabilities:['calls.read','config.read'],is_recovery:isRecovery,must_change_password:mandatory && !rotated}};
    });
    const writes=vi.spyOn(axios,'post').mockImplementation(async (url,body)=>{
        if(url==='/api/auth/change-password'){
            expect(body).toEqual({old_password:oldPassword,new_password:newPassword});
            rotated=true;
            return {data:{status:'success',message:'Password updated successfully'}};
        }
        if(url==='/api/auth/login'){
            expect((body as FormData).get('username')).toBe(username);
            expect((body as FormData).get('password')).toBe(newPassword);
            return {data:{access_token:'fixture-new-session',must_change_password:false}};
        }
        throw new Error('Unexpected test write');
    });
    render(<MemoryRouter initialEntries={['/protected']}><AuthProvider><Routes>
        <Route path="/login" element={<LoginPage/>}/>
        <Route path="/protected" element={<RequireAuth><><Sidebar/><h1>Protected settings</h1></></RequireAuth>}/>
    </Routes></AuthProvider></MemoryRouter>);
    return {writes,username};
}

async function change(mandatory: boolean) {
    if (!mandatory) fireEvent.click(await screen.findByTitle('Change Password'));
    await screen.findByRole('heading',{name:mandatory?'Password Change Required':'Change Password'});
    fireEvent.change(screen.getByLabelText('Current Password'),{target:{value:oldPassword}});
    fireEvent.change(screen.getByLabelText('New Password'),{target:{value:newPassword}});
    fireEvent.change(screen.getByLabelText('Confirm New Password'),{target:{value:newPassword}});
    fireEvent.click(screen.getByRole('button',{name:'Update Password'}));
}

afterEach(()=>{vi.restoreAllMocks();localStorage.clear();delete axios.defaults.headers.common.Authorization;});
it.each([false,true])('ends the recovery session with a sign-in notice after a password change (forced=%s)',async mandatory=>{
    const {writes,username}=showSession(true,mandatory);
    await change(mandatory);
    const signIn=await screen.findByRole('button',{name:'Sign in'});
    expect(screen.getByRole('status')).toHaveTextContent('Password updated. Sign in with your new password.');
    expect(localStorage.getItem('token')).toBeNull();
    expect(axios.defaults.headers.common.Authorization).toBeUndefined();
    expect(screen.queryByText('Failed to update password')).toBeNull();
    expect(writes.mock.calls.map(([url])=>url)).toEqual(['/api/auth/change-password']);
    fireEvent.change(screen.getByLabelText('Username'),{target:{value:username}});
    fireEvent.change(screen.getByLabelText('Password'),{target:{value:newPassword}});
    fireEvent.click(signIn);
    await screen.findByRole('heading',{name:'Protected settings'});
    expect(localStorage.getItem('token')).toBe('fixture-new-session');
});
it('renews a named account session and keeps the operator on the protected page',async()=>{
    const {writes}=showSession(false,false);
    await change(false);
    await waitFor(()=>expect(localStorage.getItem('token')).toBe('fixture-new-session'));
    expect(writes.mock.calls.map(([url])=>url)).toEqual(['/api/auth/change-password','/api/auth/login']);
    expect(await screen.findByRole('heading',{name:'Protected settings'})).toBeVisible();
    expect(screen.queryByRole('button',{name:'Sign in'})).toBeNull();
});

// @vitest-environment jsdom
import {render, screen, waitFor} from '@testing-library/react';
import {expect, it, vi} from 'vitest';
import QuerySessionBoundary from './QuerySessionBoundary';
import {useQuery} from '../lib/query';

const session = vi.hoisted(()=>({token:'old-session' as string|null, user:{username:'operator'}, capabilities:['calls.content'], isAdmin:true}));
vi.mock('../auth/AuthContext',()=>({useAuth:()=>session}));
it('drops data synchronously on demotion and logout even while an earlier request is outstanding', async()=>{
    let value = 'private caller';
    const fetcher = vi.fn(async()=>value);
    function Detail(){
        const query = useQuery('calls/detail', fetcher);
        return <p>{query.data ?? 'Loading'}</p>;
    }
    const tree=()=> <QuerySessionBoundary><Detail/></QuerySessionBoundary>;
    const view=render(tree());
    await screen.findByText('private caller');
    session.isAdmin=false; session.capabilities=[]; value='masked caller';
    view.rerender(tree());
    expect(screen.queryByText('private caller')).toBeNull();
    await screen.findByText('masked caller');
    session.token=null; value='signed out';
    view.rerender(tree());
    expect(screen.queryByText('masked caller')).toBeNull();
    await waitFor(()=>expect(fetcher).toHaveBeenCalledTimes(3));
});

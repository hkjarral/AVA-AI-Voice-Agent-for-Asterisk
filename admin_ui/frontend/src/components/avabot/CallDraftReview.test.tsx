// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup,fireEvent,render,screen} from '@testing-library/react';
import axios from 'axios';
import {afterEach,expect,it,vi} from 'vitest';
import CallDraftReview from './CallDraftReview';

vi.mock('axios');
afterEach(()=>{cleanup();vi.resetAllMocks();});
const id='a'.repeat(32);
const draft={job_id:id,version:7,content_hash:'b'.repeat(64),number:'15551234567',recipient:'Casey',
    prompt:'full instructions '.repeat(500)+'EXACT END OF PROMPT',greeting:'Exact greeting',message:'Exact approved message',
    extra_instruction:'Also mention the opening time.',fixed_boundary:'Fixed call boundary',prompt_source:'operator',agent_slug:'outbound',tools:['hangup_call'],
    authored_by:{id:'owner',name:'Original operator'},created:Math.floor(Date.now()/1000),expires:Math.floor(Date.now()/1000)+1800};

it('shows the entire stored version and submits only its exact proof after explicit review',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:draft});
    vi.mocked(axios.post).mockResolvedValue({data:{kind:'card',card:{fields:[['Status','Approval received; waiting for the engine.']]}}});
    render(<CallDraftReview draftId={id}/>);
    expect(await screen.findByText(draft.prompt)).toHaveTextContent('EXACT END OF PROMPT');
    expect(screen.getByText('Original operator')).toBeVisible();
    expect(screen.getByText(draft.extra_instruction)).toBeVisible();
    expect(screen.getByRole('button',{name:'Help for Extra instruction'})).toBeVisible();
    expect(screen.getByText('15551234567')).toBeVisible();
    const approve=screen.getByRole('button',{name:'Approve this version and call once'});
    expect(approve).toBeDisabled();
    fireEvent.click(screen.getByLabelText('I reviewed the entire draft shown above, including the full instructions.'));
    fireEvent.click(approve);
    expect(await screen.findByText('Approval received; waiting for the engine.')).toBeVisible();
    expect(axios.post).toHaveBeenCalledExactlyOnceWith('/api/chat/calling/drafts/'+id+'/approve',{version:7,content_hash:'b'.repeat(64)});
    expect(screen.queryByRole('button',{name:'Approve this version and call once'})).not.toBeInTheDocument();
});

it('blocks uncertain or stale approvals until a fresh explicit review and never retries',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:draft});
    vi.mocked(axios.post).mockRejectedValue({response:{status:409}});
    render(<CallDraftReview draftId={id}/>);
    fireEvent.click(await screen.findByLabelText('I reviewed the entire draft shown above, including the full instructions.'));
    fireEvent.click(screen.getByRole('button',{name:'Approve this version and call once'}));
    expect(await screen.findByRole('alert')).toHaveTextContent(/changed.*review/i);
    expect(screen.queryByRole('button',{name:'Approve this version and call once'})).not.toBeInTheDocument();
    expect(axios.post).toHaveBeenCalledTimes(1);
});

it('reveals no draft fields after a not-found response',async()=>{
    vi.mocked(axios.get).mockRejectedValue({response:{status:404}});
    render(<CallDraftReview draftId={id}/>);
    expect(await screen.findByRole('alert')).toHaveTextContent(/original.*linked account/i);
    expect(screen.queryByText('15551234567')).not.toBeInTheDocument();
});

it('shows the server refusal on HTTP 200 without claiming a call was approved',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:draft});
    vi.mocked(axios.post).mockResolvedValue({data:{kind:'card',card:{fields:[['Status','Calling hours are closed. Nothing was dispatched.']]}}});
    render(<CallDraftReview draftId={id}/>);
    fireEvent.click(await screen.findByLabelText('I reviewed the entire draft shown above, including the full instructions.'));
    fireEvent.click(screen.getByRole('button',{name:'Approve this version and call once'}));
    expect(await screen.findByText('Calling hours are closed. Nothing was dispatched.')).toBeVisible();
    expect(screen.queryByRole('button',{name:'Approve this version and call once'})).not.toBeInTheDocument();
});

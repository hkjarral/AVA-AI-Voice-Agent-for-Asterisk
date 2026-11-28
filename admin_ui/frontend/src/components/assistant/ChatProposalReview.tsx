import HelpTooltip from '../ui/HelpTooltip';
import axios from 'axios';
import {useEffect,useState} from 'react';
import {Button,Select} from '../ui';
import type {Proposal} from './proposalReview';

type ChatLink={id:string;channel:string;external_id:string};
const channels:Record<string,string>={telegram:'Telegram',slack:'Slack',whatsapp:'WhatsApp'};

export default function ChatProposalReview({proposal}:{proposal:Proposal}) {
    const [open,setOpen]=useState(false);
    const [links,setLinks]=useState<ChatLink[]|null>(null);
    const [selected,setSelected]=useState('');
    const [busy,setBusy]=useState(false);
    const [error,setError]=useState('');
    const [available,setAvailable]=useState(false);
    useEffect(()=>{
        if(!open)return;
        const control=new AbortController();
        axios.get<ChatLink[]>('/api/chat/me/links',{signal:control.signal}).then(({data})=>{
            if(!control.signal.aborted)setLinks(data.filter(row=>channels[row.channel]));
        }).catch(()=>{if(!control.signal.aborted)setError('Could not load your linked chats.');});
        return ()=>control.abort();
    },[open]);
    async function allow() {
        if(!selected || busy)return;
        setBusy(true);setError('');
        try {
            await axios.post('/api/chat/proposal-review',{id:proposal.id,version:proposal.version,
                content_hash:proposal.content_hash,link_id:selected});
            setAvailable(true);
        } catch {setError('This proposal or linked chat is unavailable. Review the current version and chat approval setting.');}
        finally {setBusy(false);}
    }
    if(!open)return <Button variant="secondary" onClick={()=>setOpen(true)}>Review in my direct chat</Button>;
    if(available)return <p role="status">In the selected direct chat, send <code>review proposal {proposal.id}</code> to request this version. If AVA shows a privacy notice, read it and repeat the command to receive the card.</p>;
    return <div className="w-full space-y-2">
        <p>The selected chat company will receive and store the proposal text when you retrieve it, including any changes to the Agent’s prompt or greeting.</p>
        {links?.length ? <div  className="flex items-center gap-1"><label className="block">My linked chat
            <Select value={selected} onChange={e=>setSelected(e.target.value)}>
                <option value="">Select a linked chat</option>
                {links.map(link=><option key={link.id} value={link.id}>{channels[link.channel]} · {link.external_id}</option>)}
            </Select></label><HelpTooltip ariaLabel="Help for this setting" content="Choose the linked chat account that should review this proposal."/></div> : links && <p>Link a direct chat in My Chat first.</p>}
        <Button variant="secondary" disabled={!selected || busy} onClick={()=>void allow()}>Make available in my direct chat</Button>
        {error && <p role="alert">{error}</p>}
    </div>;
}

import {useState} from 'react';
import axios from 'axios';
import {Button,ChipGroup} from '../ui';
import HelpTooltip from '../ui/HelpTooltip';
import {Modal} from '../ui/Modal';

export default function RemoveBot({onRemoved}:{onRemoved:(erase:boolean)=>void}) {
    const [open,setOpen]=useState(false);
    const [erase,setErase]=useState(false);
    const [busy,setBusy]=useState(false);
    const [error,setError]=useState('');
    async function submit() {
        if(busy)return;
        setBusy(true);setError('');
        try {
            await axios.post('/api/chat/bot/remove',{erase});
            setOpen(false);onRemoved(erase);
        } catch {
            setError('Removal is incomplete. Retry the same choice to finish safely; retained Core history is unchanged.');
        } finally {setBusy(false);}
    }
    return <>
        <Button size="sm" variant="secondary" onClick={()=>{setErase(false);setError('');setOpen(true);}}>Remove</Button>
        <Modal isOpen={open} onClose={()=>setOpen(false)} title="Remove AVA Bot?" busy={busy} footer={<>
            <Button variant="secondary" disabled={busy} onClick={()=>setOpen(false)}>Cancel</Button>
            <Button disabled={busy} onClick={()=>void submit()}>{erase ? 'Remove and erase' : 'Remove, keep data'}</Button>
        </>}>
            <p className="text-sm">Choose whether to keep AVA Bot’s data for a later reinstall or erase it.</p>
            <fieldset disabled={busy} className="mt-4 space-y-4">
                <legend className="mb-2 flex items-center gap-1 text-sm font-medium">Data after removal
                    <HelpTooltip ariaLabel="About data after removal" content="Keep lets a later reinstall resume this installation. Erase deletes optional state after agent purge acknowledgement; Core history and the original trial clock remain."/>
                </legend>
                <ChipGroup label="Data after removal" value={erase ? 'erase' : 'keep'} disabled={busy}
                    options={[{value:'keep',label:'Remove, keep data'},{value:'erase',label:'Remove and erase'}]}
                    onChange={value=>setErase(value==='erase')}/>
                <div>
                    <div className="flex items-center gap-1">
                        <h3 className="font-medium text-sm">Remove, keep data</h3>
                        <HelpTooltip ariaLabel="About keeping AVA Bot data" content="Stops the whole optional service and keeps its current identity and state for reinstall."/>
                    </div>
                    <p className="mt-1 text-sm text-muted-foreground">Stops AVA Bot chat and the agent lane. Keeps the service definition, volumes, token, installation identity, licence clock, keys, chat links and memory. Pending cards expire and the operator is told once. Reinstalling resumes this installation.</p>
                </div>
                <div>
                    <div className="flex items-center gap-1">
                        <h3 className="font-medium text-sm">Remove and erase</h3>
                        <HelpTooltip ariaLabel="About erasing AVA Bot data" content="Deletes optional state after verified purge or offline deletion. Core history and the original trial clock remain."/>
                    </div>
                    <p className="mt-1 text-sm text-muted-foreground">Stops AVA Bot chat and the agent lane. Revokes chat links and groups and purges agent data. Deletes the agent store, token, bot private and public data, harness state and setup progress. Reinstalling starts fresh onboarding. Erasing data does not restart a trial.</p>
                </div>
            </fieldset>
            <p className="mt-4 text-sm">Both choices keep Core audit, call records, delivered cards, proposals, revisions and Home history. The erase is recorded in Core audit.</p>
            <span className="mt-2 inline-flex items-center gap-1 text-xs text-muted-foreground">Agent lane only
                <HelpTooltip ariaLabel="About removing the agent lane only" content="To turn off only the agent lane, use its existing switch under Tools. Remove stops the whole AVA Bot service."/>
            </span>
            {error && <p role="alert" className="mt-3 text-sm text-danger">{error}</p>}
        </Modal>
    </>;
}

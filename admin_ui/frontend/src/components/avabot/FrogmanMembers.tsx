import HelpTooltip from '../ui/HelpTooltip';
import axios from 'axios';
import { useEffect, useRef, useState } from 'react';
import { Button, TextInput } from '../ui';

type Props = { connectionVersion?: number; groupVersion?: number };

export default function FrogmanMembers({ connectionVersion, groupVersion }: Props) {
    const [number, setNumber] = useState('');
    const [members, setMembers] = useState<string[] | null>(null);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    const request = useRef<AbortController | null>(null);
    useEffect(() => () => request.current?.abort(), []);

    async function lookup() {
        if (!connectionVersion || !groupVersion || !/^[0-9]{1,6}$/.test(number) || busy) return;
        const controller = new AbortController();
        request.current = controller;
        setMembers(null);
        setError('');
        setBusy(true);
        try {
            const { data } = await axios.get(`/api/frogman/ring-groups/${number}/members`, {
                params: { connection_version: connectionVersion, group_version: groupVersion },
                signal: controller.signal,
            });
            if (data?.group_id !== number || !Array.isArray(data.members) || data.members.length > 100 ||
                !data.members.every((item: unknown) => typeof item === 'string' && /^[0-9]{1,15}$/.test(item))) {
                throw new Error('invalid members');
            }
            if (!controller.signal.aborted) setMembers(data.members);
        } catch (failure) {
            const detail = axios.isAxiosError(failure) && failure.response?.status === 409
                ? failure.response.data?.detail : undefined;
            if (!controller.signal.aborted) setError(typeof detail === 'string' && detail.length <= 600
                ? detail : 'AVA could not verify the current members. Reload the connection or check the list in FreePBX.');
        } finally {
            if (!controller.signal.aborted) setBusy(false);
        }
    }

    return <section aria-labelledby="frogman-members-title" className="space-y-3 rounded-lg border bg-card p-4">
        <h3 id="frogman-members-title" className="font-semibold">Change ring group members in FreePBX</h3>
        {connectionVersion && groupVersion ? <form className="flex flex-wrap items-end gap-3" onSubmit={event => {event.preventDefault(); void lookup();}}>
            <div className="flex items-center gap-1"><label>Ring group number<TextInput inputMode="numeric" maxLength={6} value={number} onChange={event => {
                request.current?.abort();
                setNumber(event.target.value);
                setMembers(null);
                setError('');
                setBusy(false);
            }} /></label><HelpTooltip content="Enter the ring group number whose members you want to inspect before preparing a change."/></div>
            <Button type="submit" disabled={busy || !/^[0-9]{1,6}$/.test(number)}>Show current members</Button>
        </form> : <p>To look up members here, save the connection and enable Ring groups.</p>}
        {members !== null && <p role="status">Current members of {number}: <strong>{members.join(', ') || 'None'}</strong></p>}
        {error && <p role="alert">{error}</p>}
        <p className="text-sm">AVA can’t make this change safely in this version, because Frogman can’t confirm the list wasn’t changed by someone else in the meantime.</p>
        <ol className="list-decimal space-y-1 pl-6 text-sm">
            <li>In FreePBX, open Applications → Ring Groups and choose the ring group number.</li>
            <li>Compare the Extension List with the members you want. Edit the list there and select Submit.</li>
            <li>Select Apply Config. Reopen the ring group and verify the saved members.</li>
        </ol>
    </section>;
}

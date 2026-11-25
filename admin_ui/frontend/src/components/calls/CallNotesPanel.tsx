import axios from 'axios';
import { useEffect, useId, useRef, useState } from 'react';
import { Button, Field, TextArea, Toggle } from '../ui';

type Note = {
    id: string;
    author: string;
    text: string;
    follow_up: boolean;
    done: boolean;
    created_at: string;
    updated_at: string;
    can_edit: boolean;
    version: number;
};
type Snapshot = {notes: Note[]};
type Draft = {id?: string; text: string; follow_up: boolean};
const emptyDraft: Draft = {text:'', follow_up:false};

function formatTime(stamp: Note['updated_at']) {
    const date = new Date(stamp);
    return Number.isNaN(date.getTime()) ? '' : date.toLocaleString();
}

export function CallNotesPanel({recordId}: {recordId: string}) {
    const title = useId();
    const [notes, setNotes] = useState<Note[] | null>(null);
    const [draft, setDraft] = useState<Draft>(emptyDraft);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState('');
    const [needsRefresh, setNeedsRefresh] = useState(false);
    const [refresh, setRefresh] = useState(0);
    const request = useRef<AbortController | null>(null);
    const url = '/api/calls/' + encodeURIComponent(recordId) + '/notes';

    function failure(cause: unknown, operation: 'load' | 'add' | 'edit') {
        // Only the status determines operator copy. Server errors can contain private call data.
        const status = (cause as {response?: {status?: number}} | null)?.response?.status;
        setNeedsRefresh(true);
        if (status === 401 || status === 403 || status === 404) {
            setNotes(null);
            setDraft(emptyDraft);
            if (status === 401) setError('Your session expired. Sign in again to see call notes.');
            else if (status === 403) setError('Your account does not have permission for this action. Refresh notes to check your current access.');
            else setError('This call or note is no longer available. Refresh notes or return to Call History.');
        } else if (status === 409) {
            setError(operation === 'add'
                ? 'This call has 100 notes. Select Refresh notes to see which existing notes you can edit.'
                : 'This note changed. Select Refresh notes and compare the latest note with your draft before saving.');
        } else if (status === 503) {
            setError('AVA could not access the notes. Ask an administrator to check the shared call history connection in System, then select Refresh notes.');
        } else if (status === 422) {
            setNeedsRefresh(false);
            setError('Check the note text and use 1 to 2000 characters. Select Save changes or Add note to try again.');
        } else {
            setError(operation !== 'load'
                ? 'AVA could not confirm the change. Refresh notes to see what was saved before trying again.'
                : 'AVA could not load call notes. Check your connection and select Refresh notes.');
        }
    }

    useEffect(() => {
        const controller = new AbortController();
        request.current = controller;
        setBusy(true);
        axios.get<Snapshot>(url, {signal:controller.signal}).then(({data}) => {
            if (controller.signal.aborted) return;
            if (!Array.isArray(data?.notes)) throw new Error();
            setNotes(data.notes);
            setDraft(current => current.id && !data.notes.some(note => note.id === current.id && note.can_edit)
                ? emptyDraft : current);
            setNeedsRefresh(false);
            setError('');
        }).catch((cause: unknown) => {
            if (!controller.signal.aborted) failure(cause, 'load');
        }).finally(() => {
            if (request.current === controller && !controller.signal.aborted) {
                request.current = null;
                setBusy(false);
            }
        });
        return () => {
            controller.abort();
            request.current?.abort();
            request.current = null;
        };
    }, [url, refresh]);

    async function save(body: Partial<Pick<Note, 'text'|'follow_up'|'done'>>, note?: Note) {
        if (request.current || needsRefresh || !notes || (note && !note.can_edit)) return;
        const controller = new AbortController();
        request.current = controller;
        setBusy(true);
        try {
            const config = {signal:controller.signal};
            const response = note
                ? await axios.patch<Snapshot>(url + '/' + encodeURIComponent(note.id), {...body,expected_version:note.version}, config)
                : await axios.post<Snapshot>(url, body, config);
            if (controller.signal.aborted) return;
            if (!Array.isArray(response.data?.notes)) throw new Error();
            setNotes(response.data.notes);
            if (body.text !== undefined) setDraft(emptyDraft);
            setError('');
        } catch (cause) {
            if (!controller.signal.aborted) failure(cause, note ? 'edit' : 'add');
        } finally {
            if (request.current === controller && !controller.signal.aborted) {
                request.current = null;
                setBusy(false);
            }
        }
    }

    const editing = notes?.find(note => note.id === draft.id);
    const locked = busy || needsRefresh;
    const atCapacity = !editing && notes !== null && notes.length >= 100;
    return <section aria-labelledby={title} className="space-y-3 rounded-lg border p-4">
        <h3 id={title} className="font-semibold">Call notes</h3>
        {error && <div className="space-y-2">
            <p role="alert">{error}</p>
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => setRefresh(value => value + 1)}>
                Refresh notes
            </Button>
        </div>}
        {notes === null && !error && <p role="status">Loading notes…</p>}
        {notes && <>
            {notes.length === 0 && <p className="text-sm text-muted-foreground">No notes on this call yet.</p>}
            {notes.length > 0 && <ul className="divide-y">
                {notes.map(note => <li key={note.id} className="space-y-1.5 py-2">
                    <div className="flex flex-wrap items-center gap-2 text-sm">
                        <span className="font-medium">{note.author}</span>
                        <span className="text-muted-foreground">{formatTime(note.updated_at)}</span>
                        {note.follow_up && <span>{note.done ? 'Follow-up complete' : 'Open follow-up'}</span>}
                    </div>
                    <p className="whitespace-pre-wrap break-words">{note.text}</p>
                    {note.can_edit && <div className="flex flex-wrap gap-2">
                        <Button size="sm" variant="secondary" disabled={locked || !!draft.id || !!draft.text || draft.follow_up}
                            onClick={() => setDraft({id:note.id,text:note.text,follow_up:note.follow_up})}>Edit</Button>
                        {note.follow_up && <Button size="sm" variant="secondary" disabled={locked || !!draft.id}
                            onClick={() => void save({done:!note.done},note)}>{note.done ? 'Reopen' : 'Mark done'}</Button>}
                    </div>}
                </li>)}
            </ul>}
            <form className="space-y-2" onSubmit={event => {
                event.preventDefault();
                const text = draft.text.trim();
                if (!text || text.length > 2000 || atCapacity || (draft.id && !editing)) return;
                void save({text,follow_up:draft.follow_up},editing);
            }}>
                {atCapacity && <p role="status">This call has 100 notes. Edit an existing note if you have permission.</p>}
                <Field label={draft.id ? 'Edit note' : 'New note'}>
                    <TextArea maxLength={2000} value={draft.text} disabled={busy || atCapacity}
                        onChange={event => setDraft({...draft,text:event.target.value})}/>
                </Field>
                <label className="flex items-center gap-2 text-sm">
                    <Toggle role="checkbox" checked={draft.follow_up} disabled={busy || atCapacity}
                        onChange={event => setDraft({...draft,follow_up:event.target.checked})}/>
                    Needs follow-up
                </label>
                <div className="flex gap-2">
                    <Button size="sm" type="submit" disabled={locked || atCapacity || !draft.text.trim()}>
                        {draft.id ? 'Save changes' : 'Add note'}
                    </Button>
                    {(draft.id || draft.text || draft.follow_up) && <Button size="sm" variant="secondary" disabled={busy}
                        onClick={() => setDraft(emptyDraft)}>{draft.id ? 'Cancel edit' : 'Clear draft'}</Button>}
                </div>
            </form>
        </>}
    </section>;
}

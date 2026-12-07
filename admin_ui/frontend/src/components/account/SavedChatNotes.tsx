import axios from 'axios';
import { useEffect, useRef, useState } from 'react';
import { Button } from '../ui';

type Note = { id: number; text: string };

function NoteList() {
    const [notes, setNotes] = useState<Note[] | null>(null);
    const [selected, setSelected] = useState<number | null>(null);
    const [deleting, setDeleting] = useState(false);
    const [error, setError] = useState('');
    const [version, setVersion] = useState(0);
    const mutation = useRef<AbortController | null>(null);

    useEffect(() => () => mutation.current?.abort(), []);
    useEffect(() => {
        const controller = new AbortController();
        setNotes(null);
        setSelected(null);
        setError('');
        axios.get<Note[]>('/api/chat/me/notes', {signal: controller.signal})
            .then(({data}) => { if (!controller.signal.aborted) setNotes(data); })
            .catch(() => { if (!controller.signal.aborted) setError('Could not load your saved notes.'); });
        return () => controller.abort();
    }, [version]);

    async function remove(number: number) {
        if (mutation.current) return;
        const controller = new AbortController();
        mutation.current = controller;
        setDeleting(true);
        setError('');
        try {
            await axios.delete('/api/chat/me/notes/' + number, {signal: controller.signal});
            if (!controller.signal.aborted) setVersion(v => v + 1);
        } catch {
            if (!controller.signal.aborted) setError('Could not confirm deletion. Refresh your notes before trying again.');
        } finally {
            if (!controller.signal.aborted) setDeleting(false);
            mutation.current = null;
        }
    }

    return <>
        {error && <p role="alert">{error}</p>}
        {notes === null && !error && <p role="status">Loading your saved notes…</p>}
        {notes?.length === 0 && <p>You have no saved notes.</p>}
        {notes && notes.length > 0 && <ul className="divide-y">
            {notes.map(note => <li key={note.id} className="space-y-2 py-2">
                <span className="text-sm text-muted-foreground">Note {note.id}</span>
                <p className="whitespace-pre-wrap break-words">{note.text}</p>
                {selected === note.id ? <div className="flex gap-2">
                    <Button variant="danger" disabled={deleting} onClick={() => void remove(note.id)}>Confirm deletion</Button>
                    <Button variant="ghost" disabled={deleting} onClick={() => setSelected(null)}>Cancel</Button>
                </div> : <Button variant="secondary" aria-label={'Delete note ' + note.id} disabled={deleting} onClick={() => setSelected(note.id)}>Delete</Button>}
            </li>)}
        </ul>}
        <Button variant="ghost" disabled={deleting} onClick={() => setVersion(v => v + 1)}>Refresh notes</Button>
    </>;
}

export default function SavedChatNotes() {
    const [open, setOpen] = useState(false);
    return <section aria-label="My saved notes" className="space-y-2 border-t pt-4">
        <h3 className="font-semibold">My saved notes</h3>
        <p className="text-sm text-muted-foreground">Send “remember that …” in a linked direct chat to save a note for yourself.</p>
        <Button variant="secondary" aria-expanded={open} onClick={() => setOpen(!open)}>
            {open ? 'Hide my saved notes' : 'Show my saved notes'}
        </Button>
        {open && <NoteList/>}
    </section>;
}

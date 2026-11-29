import {useLayoutEffect, useRef, useState} from 'react';
import {ArrowDown, MessageSquareText, X} from 'lucide-react';
import {Link} from 'react-router-dom';
import {Select} from '../ui/Select';
import {Toggle} from '../ui/Toggle';
import {useLiveTranscript} from '../../hooks/useLiveTranscript';
import type {RuntimeCall} from '../../utils/topologyModel';
import './TranscriptDrawer.css';

export type TranscriptDrawerProps = {
    reference: string;
    agentName: string;
    routeLabel: string;
    calls: readonly RuntimeCall[];
    onSelectCall: (reference: string) => void;
    onClose: () => void;
};

function localTime(at: string) {
    const date = new Date(at);
    return Number.isNaN(date.getTime()) ? 'Time unavailable' : date.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', hour12: false});
}

function callLabel(startedAt: string | null | undefined) {
    if (!startedAt || Number.isNaN(Date.parse(startedAt))) return 'Start time unavailable';
    return `Started ${localTime(startedAt)} · ${Math.max(0, Math.floor((Date.now() - Date.parse(startedAt)) / 60000))} min`;
}

type ReadingAnchor = {id: string; offset: number};
function readingAnchor(list: HTMLOListElement | null): ReadingAnchor | null {
    if (!list) return null;
    const bounds = list.getBoundingClientRect();
    const entry = [...list.children].find(child => child.getBoundingClientRect().bottom > bounds.top);
    return entry instanceof HTMLElement && entry.dataset.messageId ? {id: entry.dataset.messageId, offset: entry.getBoundingClientRect().top - bounds.top} : null;
}

const stateCopy = {
    waiting: 'Waiting for the first utterance',
    live: null,
    stale: 'Connection lost · retrying',
    ended: 'Call ended',
    expired: 'This call is no longer available',
    unavailable: 'Live transcript unavailable right now',
    'no-access': 'You do not have access to live transcripts',
};

// Remount local presentation state when the selected call changes.
export function TranscriptDrawer(props: TranscriptDrawerProps) {
    return <SelectedTranscriptDrawer key={props.reference} {...props} />;
}

function SelectedTranscriptDrawer({reference, agentName, routeLabel, calls, onSelectCall, onClose}: TranscriptDrawerProps) {
    const {state, messages, data} = useLiveTranscript(reference);
    const [autoScroll, setAutoScroll] = useState(true);
    const [unread, setUnread] = useState(0);
    const highestId = useRef(Math.max(0, ...messages.map(message => message.id)));
    const list = useRef<HTMLOListElement>(null);
    const close = useRef<HTMLButtonElement>(null);
    const scrollPosition = useRef(0);
    const anchor = useRef<ReadingAnchor | null>(null);
    const allowed = state !== 'no-access';
    const visibleMessages = allowed && data?.capability !== 'none' ? messages : [];
    const selectedCall = calls.find(call => call.reference === reference);
    const startedAt = data?.started_at ?? selectedCall?.started_at;
    const copy = data?.capability === 'none' && state === 'waiting' ? null : stateCopy[state];

    useLayoutEffect(() => {
        close.current?.focus({preventScroll: true});
    }, []);

    useLayoutEffect(() => {
        const added = messages.filter(message => message.id > highestId.current);
        highestId.current = Math.max(highestId.current, ...messages.map(message => message.id));
        if (autoScroll) {
            list.current?.scrollTo?.({top: list.current.scrollHeight, behavior: 'instant'});
            scrollPosition.current = list.current?.scrollTop ?? 0;
        } else {
            if (added.length) setUnread(previous => previous + added.length);
            // Keep the visible entry anchored if a correction changes text above it.
            const element = list.current;
            if (element) {
                const entry = anchor.current && [...element.children].find(child => (child as HTMLElement).dataset.messageId === anchor.current?.id);
                const adjustment = entry && anchor.current ? entry.getBoundingClientRect().top - element.getBoundingClientRect().top - anchor.current.offset : 0;
                element.scrollTop = scrollPosition.current + adjustment;
                scrollPosition.current = element.scrollTop;
                anchor.current = readingAnchor(element);
            }
        }
    }, [messages, autoScroll]);

    const catchUp = () => {
        setUnread(0);
        setAutoScroll(true);
        list.current?.scrollTo?.({top: list.current.scrollHeight, behavior: 'instant'});
    };

    return <section className="transcript-drawer" role="dialog" aria-label="Live transcript" onKeyDown={event => {
        if (event.key === 'Escape') {
            event.stopPropagation();
            onClose();
        }
    }}>
        <header className="transcript-drawer-header">
            <div className="transcript-drawer-title"><MessageSquareText size={18} aria-hidden="true"/><h2>Live transcript</h2></div>
            <button type="button" ref={close} className="transcript-drawer-close" aria-label="Close live transcript" onClick={onClose}><X size={18} aria-hidden="true"/></button>
            <p className="transcript-drawer-context"><strong>{agentName}</strong><span aria-hidden="true"> · </span><span>{routeLabel}</span></p>
            <p className="transcript-drawer-call" aria-label="Selected call">{callLabel(startedAt)}</p>
            <label className="transcript-drawer-selector">Call
                <Select aria-label="Call" value={reference} onChange={event => onSelectCall(event.target.value)}>
                    {!selectedCall && <option value={reference}>{callLabel(startedAt)}</option>}
                    {calls.map(call => <option key={call.reference} value={call.reference}>{callLabel(call.reference === reference ? startedAt : call.started_at)}</option>)}
                </Select>
            </label>
        </header>
        {copy && <div className="transcript-drawer-status" role="status"><p>{copy}</p>
            {state === 'ended' && data?.history_record_id && <Link to={`/history?id=${encodeURIComponent(data.history_record_id)}`}>Open in Call history</Link>}
        </div>}
        {allowed && data?.capability === 'none' && <p className="transcript-drawer-empty">Live transcript is not available for this provider</p>}
        <ol ref={list} tabIndex={0} className="transcript-drawer-messages" aria-label="Transcript messages" aria-live={autoScroll ? 'polite' : 'off'} aria-relevant="additions text" onScroll={event => { scrollPosition.current = event.currentTarget.scrollTop; anchor.current = readingAnchor(event.currentTarget); }}>
            {visibleMessages.map(message => <li key={message.id} data-message-id={message.id} className={`transcript-drawer-message transcript-drawer-message-${message.role}`}>
                <div className="transcript-drawer-message-meta"><strong>{message.role === 'caller' ? 'Caller' : 'AVA'}</strong><time dateTime={message.at}>{localTime(message.at)}</time>
                    {message.interrupted && <span className="transcript-drawer-tag">interrupted</span>}
                    {message.corrected && <span className="transcript-drawer-tag">edited</span>}
                </div>
                <p>{message.text}</p>
            </li>)}
        </ol>
        <footer className="transcript-drawer-footer">
            <div className="transcript-drawer-scroll-controls"><label><Toggle role="checkbox" checked={autoScroll} onChange={event => {
                if (event.target.checked) catchUp();
                else { anchor.current = readingAnchor(list.current); setAutoScroll(false); }
            }}/>Auto-scroll</label>
                {!autoScroll && unread > 0 && allowed && <button type="button" onClick={catchUp}><ArrowDown size={14} aria-hidden="true"/>{unread} new</button>}
            </div>
            {allowed && data?.capability === 'finals_lagged' && <p>Caller text may appear after the reply completes (provider limitation)</p>}
            {allowed && data?.capability === 'finals_no_corrections' && <p>Interrupted replies are marked, not corrected</p>}
            {allowed && data?.truncated && <p>Earlier messages are not available</p>}
            {allowed && data?.history_stored === false && <p>Call history is off · this transcript is not stored</p>}
        </footer>
    </section>;
}

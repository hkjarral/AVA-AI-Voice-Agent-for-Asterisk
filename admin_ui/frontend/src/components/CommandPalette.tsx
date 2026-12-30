import { useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { MessageCircle, Search } from 'lucide-react';
import { useAuth } from '../auth/AuthContext';
import { openAskAva } from './assistant/AskAvaDrawer';
import { NAV, topologyPage, type NavItem, visibleItem } from './layout/nav';
import { Modal } from './ui/Modal';
import { TextInput } from './ui/TextInput';

// Topology is a view of Home with its own palette destination.
const paletteGroups = NAV.map(group => group.title === 'Overview'
    ? { ...group, items: [...group.items, topologyPage] } : group);

export const openCommandPalette = () => window.dispatchEvent(new Event('ava:search'));
function matches(text: string, query: string) {
    let index = 0;
    for (const char of text.toLowerCase()) if (char === query[index]) index++;
    return index === query.length;
}

export default function CommandPalette() {
    const [open, setOpen] = useState(false);
    const [query, setQuery] = useState('');
    const [index, setIndex] = useState(0);
    const access = useAuth();
    const navigate = useNavigate();
    const input = useRef<HTMLInputElement>(null);
    const results = useRef<HTMLDivElement>(null);
    const search = query.trim().toLowerCase();
    const items = useMemo(
        () =>
            paletteGroups.flatMap(group =>
                group.items
                    .filter(
                        item =>
                            visibleItem(item, access) &&
                            (!search ||
                                [item.label, item.path, group.title, ...(item.keywords ?? [])].some(text =>
                                    matches(text, search)
                                ))
                    )
                    .map(item => ({ item, group: group.title }))
            ),
        [access.isAdmin, access.capabilities, access.apiDocsEnabled, search]
    );
    const ask =
        access.capabilities.includes('calls.read') &&
        (!items.length || !search || matches('Ask AVA', search));
    const count = items.length + Number(ask);
    const selected = Math.min(index, count - 1);
    useEffect(() => {
        const show = () => {
            setQuery('');
            setIndex(0);
            setOpen(true);
        };
        const shortcut = (event: KeyboardEvent) => {
            if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
                event.preventDefault();
                if (open) setOpen(false);
                else show();
            }
        };
        window.addEventListener('ava:search', show);
        window.addEventListener('keydown', shortcut);
        return () => {
            window.removeEventListener('ava:search', show);
            window.removeEventListener('keydown', shortcut);
        };
    }, [open]);
    useEffect(() => {
        if (open) input.current?.focus();
    }, [open]);
    useEffect(() => {
        results.current?.children[selected]?.scrollIntoView?.({ block: 'nearest' });
    }, [selected]);
    function hit(item: NavItem) {
        setOpen(false);
        if (!item.external) navigate(item.path);
    }
    function askAva() {
        setOpen(false);
        openAskAva(query.trim() ? { question: query.trim() } : undefined);
    }
    return (
        <Modal isOpen={open} onClose={() => setOpen(false)} title="Command Palette">
            <div className="flex items-center gap-2">
                <Search size={18} aria-hidden="true" />
                <TextInput
                    ref={input}
                    aria-label="Search or ask AVA"
                    placeholder="Search or ask AVA"
                    value={query}
                    maxLength={4000}
                    className="w-full rounded border bg-background px-3 py-2 text-sm"
                    onChange={event => {
                        setQuery(event.target.value);
                        setIndex(0);
                    }}
                    onKeyDown={event => {
                        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
                            event.preventDefault();
                            setIndex(
                                Math.max(
                                    0,
                                    Math.min(count - 1, selected + (event.key === 'ArrowDown' ? 1 : -1))
                                )
                            );
                        } else if (event.key === 'Enter' && selected >= 0) {
                            event.preventDefault();
                            (results.current?.children[selected] as HTMLElement | undefined)?.click();
                        }
                    }}
                />
            </div>
            <div ref={results} aria-label="Search results" className="mt-3 max-h-[50vh] overflow-y-auto">
                {items.map(({ item, group }, i) => {
                    const content = (
                        <>
                            <item.icon size={16} aria-hidden="true" />
                            <span className="flex-1 text-left">{item.label}</span>
                            <small>{group}</small>
                        </>
                    );
                    const style = `w-full flex items-center gap-2 px-3 py-2 rounded-md text-sm ${i === selected ? 'bg-accent' : ''}`;
                    return item.external ? (
                        <a
                            key={item.path}
                            href={item.path}
                            target="_blank"
                            rel="noopener noreferrer"
                            onMouseEnter={() => setIndex(i)}
                            onClick={() => hit(item)}
                            className={style}
                        >
                            {content}
                        </a>
                    ) : (
                        <button
                            key={item.path}
                            type="button"
                            onMouseEnter={() => setIndex(i)}
                            onClick={() => hit(item)}
                            className={style}
                        >
                            {content}
                        </button>
                    );
                })}
                {ask && (
                    <button
                        type="button"
                        onMouseEnter={() => setIndex(items.length)}
                        onClick={askAva}
                        className={`flex items-center gap-2 w-full p-2 rounded-md text-sm ${selected === items.length ? 'bg-accent' : ''}`}
                    >
                        <MessageCircle size={16} />
                        {query.trim() ? `Ask AVA: ${query.trim()}` : 'Ask AVA'}
                    </button>
                )}
            </div>
            {!count && (
                <p role="status" className="text-sm text-muted-foreground">
                    No matching pages
                </p>
            )}
        </Modal>
    );
}

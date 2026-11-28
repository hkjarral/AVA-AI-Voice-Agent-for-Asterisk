import type { Key, ReactNode } from 'react';
import { focusRing } from './fieldControl';
import { Skeleton } from './Skeleton';

interface Column<T> {
    key: string;
    /** Plain text only: column headers carry no help glyph (R3). */
    header: string;
    render?: (row: T) => ReactNode;
    align?: 'left' | 'center' | 'right';
}
interface Props<T> {
    columns: Column<T>[];
    rows: T[];
    onRowClick?: (row: T) => void;
    rowKey?: (row: T) => Key;
    caption?: string;
    empty: ReactNode;
    loading?: boolean;
}

const alignment = { left: 'text-left', center: 'text-center', right: 'text-right' };

export function DataTable<T extends object>({ columns, rows, onRowClick, rowKey, caption, empty, loading }: Props<T>) {
    if (loading) return <Skeleton />;
    if (!rows.length) return <div className="p-4 text-sm text-muted-foreground">{empty}</div>;
    return <div className="overflow-x-auto"><table className="w-full border-collapse text-sm">
        {caption && <caption className="sr-only">{caption}</caption>}
        <thead><tr>{columns.map(c => <th key={c.key} scope="col"
            className={'border-b px-4 py-2 text-xs font-medium uppercase tracking-wide text-muted-foreground ' + alignment[c.align ?? 'left']}>
            {c.header}</th>)}</tr></thead>
        <tbody>{rows.map((row, i) => <tr key={rowKey ? rowKey(row) : i} tabIndex={onRowClick ? 0 : undefined}
            className={onRowClick ? 'cursor-pointer hover:bg-surface-2 ' + focusRing : undefined}
            onClick={onRowClick && (e => {
                if (!(e.target as Element).closest('a,button,input,select,textarea,[role="button"],[contenteditable="true"]')) onRowClick(row);
            })} onKeyDown={onRowClick && (e => {
                if (e.target === e.currentTarget && (e.key === 'Enter' || e.key === ' ')) {
                    e.preventDefault();
                    onRowClick(row);
                }
            })}>
            {columns.map(c => <td key={c.key} className={'border-b px-4 py-3 tabular-nums ' + alignment[c.align ?? 'left']}>
                {c.render ? c.render(row) : String(row[c.key as keyof T] ?? '')}
            </td>)}
        </tr>)}</tbody>
    </table></div>;
}

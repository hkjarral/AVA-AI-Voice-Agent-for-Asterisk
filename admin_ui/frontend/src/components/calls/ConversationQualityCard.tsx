import type { ReactNode } from 'react';
import { CardRow, type MetricCard } from '../shell/CardRow';
export interface ConversationQualityProps {
    figures: MetricCard['figures'];
    endedBy?: { caller: number; ava: number; unknown: number } | null;
    footnote?: ReactNode;
    action?: ReactNode;
    subLabel?: string;
    unavailable?: string;
}
export function conversationQualityCard({
    figures,
    endedBy,
    footnote,
    action,
    subLabel,
    unavailable,
}: ConversationQualityProps): MetricCard {
    return {
        id: 'quality',
        label: 'Conversation quality',
        subLabel,
        action,
        figures,
        figureColumns: figures.length === 3 ? 3 : figures.length === 2 ? 2 : undefined,
        beforeFigures: <HangupSplit endedBy={endedBy} unavailable={unavailable} />,
        note: footnote,
    };
}
export function ConversationQualityCard(props: ConversationQualityProps) {
    return <CardRow cards={[conversationQualityCard(props)]} />;
}
/** Who-hung-up split (caller % · AVA %) with the caller share in the accent; no help glyph. */
export function HangupSplit({ endedBy, unavailable }: Pick<ConversationQualityProps, 'endedBy' | 'unavailable'>) {
    const caller = endedBy?.caller ?? 0,
        ava = endedBy?.ava ?? 0,
        known = caller + ava;
    const missing = unavailable ?? (endedBy == null ? 'Hang-up data unavailable' : undefined);
    const callerPercent = known ? Math.round((caller / known) * 100) : 0;
    const unknown = endedBy?.unknown ? ` · ${endedBy.unknown.toLocaleString()} without a recorded ended-by` : '';
    return (
        <div className="mt-3 text-xs text-muted-foreground">
            <div className="flex items-center justify-between gap-2 tabular-nums">
                {missing ? (
                    <span>{missing}</span>
                ) : known ? (
                    <>
                        <span>Caller hung up {callerPercent}%</span>
                        <span>{100 - callerPercent}% AVA hung up</span>
                    </>
                ) : (
                    <span>Who hung up · recorded from 8.0 onward</span>
                )}
            </div>
            <div
                role="img"
                aria-label={missing ?? (known ? `Caller ${callerPercent}%, AVA ${100 - callerPercent}%${unknown}` : 'No recorded hang-up samples')}
                className="mt-2 flex h-1.5 overflow-hidden rounded-full bg-muted"
            >
                {!missing && known > 0 && (
                    <>
                        <span className="bg-brand-text" style={{ width: `${(caller / known) * 100}%` }} />
                        <span className="bg-muted-foreground/45" style={{ width: `${(ava / known) * 100}%` }} />
                    </>
                )}
            </div>
        </div>
    );
}

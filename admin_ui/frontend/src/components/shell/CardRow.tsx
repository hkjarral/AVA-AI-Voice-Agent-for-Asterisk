import type { ReactNode } from 'react';
import HelpTooltip from '../ui/HelpTooltip';
export interface MetricCard {
 id: string; label: string; help: string; subLabel?: string;
 figures: {value: ReactNode; caption: string; help: string}[]; figureColumns?: 2 | 3;
 pills?: ReactNode; note?: ReactNode; action?: ReactNode; content?: ReactNode; beforeFigures?: ReactNode;
}
export function CardRow({cards}: {cards: readonly MetricCard[]}) {
 return <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">{cards.map(card=><article key={card.id} className="min-w-0 rounded-xl border bg-card p-4 text-card-foreground"><section aria-label={card.label} className="flex h-full min-w-0 flex-col">
  <div className="flex flex-wrap items-start justify-between gap-2"><div className="flex items-center gap-2 text-sm font-medium"><h2>{card.label}</h2><HelpTooltip content={card.help} ariaLabel={`About ${card.label}`}/></div>{card.action}</div>
  {card.subLabel && <p className="text-xs text-muted-foreground tabular-nums">{card.subLabel}</p>}
  {card.beforeFigures}
  {!!card.figures.length && <div className={card.figureColumns ? `mt-3 grid gap-4 ${card.figureColumns===3?'grid-cols-3':'grid-cols-2'}` : "mt-3 flex flex-wrap gap-4"}>{card.figures.map((figure,i)=><div key={i} className={card.figureColumns?'min-w-0':undefined}><div className={`${card.figureColumns?'text-xl':'text-2xl'} font-semibold tabular-nums`}>{figure.value}</div><div className="flex items-center gap-1 text-xs text-muted-foreground">{card.figureColumns?<span className="min-w-0 break-words">{figure.caption}</span>:figure.caption}<HelpTooltip content={figure.help} ariaLabel={`${figure.caption} help`}/></div></div>)}</div>}
  {card.content}
  {card.pills && <div className="mt-3 flex flex-wrap gap-2">{card.pills}</div>}
  {card.note && <div className="mt-3 text-xs text-muted-foreground tabular-nums">{card.note}</div>}
 </section></article>)}</div>;
}

import type { ReactNode } from 'react';
import HelpTooltip from '../ui/HelpTooltip';
export interface MetricCard {
 id: string; label: string; help: string; subLabel?: string;
 figures: {value: ReactNode; caption: string; help: string}[];
 pills?: ReactNode; note?: ReactNode;
}
export function CardRow({cards}: {cards: readonly MetricCard[]}) {
 return <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">{cards.map(card=><article key={card.id} className="min-w-0 rounded-lg border bg-card p-4 text-card-foreground">
  <div className="flex items-center gap-2 text-sm font-medium">{card.label}<HelpTooltip content={card.help} ariaLabel={`About ${card.label}`}/></div>
  {card.subLabel && <p className="text-xs text-muted-foreground">{card.subLabel}</p>}
  <div className="mt-3 flex flex-wrap gap-4">{card.figures.map((figure,i)=><div key={i}><div className="text-2xl font-semibold tabular-nums">{figure.value}</div><div className="flex items-center gap-1 text-xs text-muted-foreground">{figure.caption}<HelpTooltip content={figure.help} ariaLabel={`${figure.caption} help`}/></div></div>)}</div>
  {card.pills && <div className="mt-3 flex flex-wrap gap-2">{card.pills}</div>}
  {card.note && <div className="mt-3 text-xs text-muted-foreground">{card.note}</div>}
 </article>)}</div>;
}

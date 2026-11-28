import type { ReactNode } from 'react';
export interface MetricCard {
 id: string; label: string; subLabel?: string;
 /** @deprecated Not rendered: card titles and figures carry no help glyph (R3); put a needed definition in `note`. */
 help?: string;
 /** `help` is deprecated and not rendered, as above. */
 figures: {value: ReactNode; caption: string; help?: string}[]; figureColumns?: 2 | 3;
 pills?: ReactNode; note?: ReactNode; action?: ReactNode; content?: ReactNode; beforeFigures?: ReactNode;
}
export function CardRow({cards}: {cards: readonly MetricCard[]}) {
 return <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">{cards.map(card=><article key={card.id} className="min-w-0 rounded-xl border bg-card p-4 text-card-foreground"><section aria-label={card.label} className="flex h-full min-w-0 flex-col">
  <div className="flex flex-wrap items-start justify-between gap-2"><h2 className="text-sm font-medium">{card.label}</h2>{card.action}</div>
  {card.subLabel && <p className="text-xs text-muted-foreground tabular-nums">{card.subLabel}</p>}
  {card.beforeFigures}
  {!!card.figures.length && <div className={card.figureColumns ? `mt-3 grid gap-4 ${card.figureColumns===3?'grid-cols-3':'grid-cols-2'}` : "mt-3 flex flex-wrap gap-4"}>{card.figures.map((figure,i)=><div key={i} className={card.figureColumns?'min-w-0':undefined}><div className={`${card.figureColumns?'text-xl':'text-2xl'} font-semibold tabular-nums`}>{figure.value}</div><div className="text-xs text-muted-foreground">{card.figureColumns?<span className="min-w-0 break-words">{figure.caption}</span>:figure.caption}</div></div>)}</div>}
  {card.content}
  {card.pills && <div className="mt-3 flex flex-wrap gap-2">{card.pills}</div>}
  {card.note && <div className="mt-3 text-xs text-muted-foreground tabular-nums">{card.note}</div>}
 </section></article>)}</div>;
}

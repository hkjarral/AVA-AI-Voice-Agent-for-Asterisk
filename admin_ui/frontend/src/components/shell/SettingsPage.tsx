import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { ArrowLeft } from 'lucide-react';
import { PageHeader } from '../ui/PageHeader';
import { TabStrip, type PageTab } from './TabStrip';
export function SettingsPage({back,eyebrow,name,pills,actions,onSave,saving=false,saveDisabled=false,tabs,children,description="Changes apply to new calls after saving."}: {
 description?:ReactNode;back:{to:string;label:string};eyebrow:string;name:ReactNode;pills?:ReactNode;actions?:ReactNode;
 onSave:()=>void;saving?:boolean;saveDisabled?:boolean;tabs:readonly PageTab[];children:ReactNode;
}) {
 return <div className="space-y-6"><Link to={back.to} className="inline-flex items-center gap-2 text-sm text-muted-foreground hover:text-foreground"><ArrowLeft size={16}/>{back.label}</Link>
 <PageHeader eyebrow={eyebrow} title={<span className="flex flex-wrap items-center gap-2">{name}{pills}</span>} description={description} actions={<div className="flex flex-wrap gap-2">{actions ?? <button type="button" disabled={saving||saveDisabled} onClick={onSave} className="rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50">{saving?'Saving…':'Save'}</button>}</div>}/>
 <TabStrip tabs={tabs}/><div className="space-y-6">{children}</div></div>;
}
export function SettingsSection({title,children}: {title:string;children:ReactNode}) {
 return <section className="scroll-mt-24 rounded-lg border bg-card p-5"><h2 className="mb-4 font-semibold">{title}</h2>{children}</section>;
}

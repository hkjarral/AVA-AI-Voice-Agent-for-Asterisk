import {useState, type ReactNode} from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { ArrowLeft } from 'lucide-react';
import { PageHeader } from '../ui/PageHeader';
import { TabStrip, type PageTab } from './TabStrip';
import {SettingsNoticeContext, useSavedNotice} from './SavedNotice';
import type {SaveResult} from '../../hooks/useSettingsForm';
function SavedNoticeReceipt({result,saving}: {result?:SaveResult;saving:boolean}) {
 useSavedNotice(result, !saving, 'Applies to new calls');
 return null;
}
export function SettingsPage({back,eyebrow,name,pills,actions,secondaryActions,savedResult,onSave,saving=false,saveDisabled=false,tabs,children,description="Changes apply to new calls after saving."}: {
 description?:ReactNode;back:{to:string;label:string};eyebrow:string;name:ReactNode;pills?:ReactNode;actions?:ReactNode;secondaryActions?:ReactNode;
 onSave:()=>void;saving?:boolean;saveDisabled?:boolean;savedResult?:SaveResult;tabs:readonly PageTab[];children:ReactNode;
}) {
 const [footer,setFooter] = useState<HTMLDivElement|null>(null);
 const navigate = useNavigate();
 return <SettingsNoticeContext.Provider value={{footer,navigate}}><SavedNoticeReceipt result={savedResult} saving={saving}/><div className="mx-auto w-full max-w-6xl space-y-6"><Link to={back.to} className="inline-flex items-center gap-2 text-sm text-muted-foreground hover:text-foreground"><ArrowLeft size={16}/>{back.label}</Link>
 <PageHeader eyebrow={eyebrow} title={<span className="flex flex-wrap items-center gap-2">{name}{pills}</span>} description={description} actions={<div className="flex flex-wrap gap-2">{actions ?? <button type="button" disabled={saving||saveDisabled} onClick={onSave} className="rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50">{saving?'Saving…':'Save'}</button>}</div>}/>
 <TabStrip tabs={tabs}/><div className="space-y-6">{children}</div><div ref={setFooter} className="flex flex-wrap gap-2 empty:hidden" aria-label="Additional settings actions">{secondaryActions}</div></div></SettingsNoticeContext.Provider>;
}
export function SettingsSection({title,children}: {title:string;children:ReactNode}) {
 return <section className="scroll-mt-24 rounded-lg border bg-card p-5"><h2 className="mb-4 font-semibold">{title}</h2>{children}</section>;
}

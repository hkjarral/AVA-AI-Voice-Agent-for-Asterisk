import ReactMarkdown from 'react-markdown';
import guide from 'virtual:ava-bot-guide';

const sections=new Map(guide.split(/^## /m).slice(1).map(section=>{
    const newline=section.indexOf('\n');
    return [section.slice(0,newline).trim(),section.slice(newline).trim()];
}));

/** Render the operator manual itself so packaged help and on-screen steps stay together. */
export default function ExternalSetupGuide({title,expanded=false,optional=false,summary}:{title:string;expanded?:boolean;
    /** Disclosure label when it should differ from the manual's section title. */
    summary?:string;
    /** Render nothing when the manual has no such section yet (titles from a docs change that has not landed). */
    optional?:boolean}) {
    const body=sections.get(title);
    if(!body) {
        if(optional) return null;
        throw new Error('Missing setup instructions for '+title);
    }
    return <details open={expanded} className="rounded-md border p-3 text-sm">
        <summary className="cursor-pointer font-medium">{summary ?? title}</summary>
        <div className="mt-3 space-y-3 [&_ol]:list-decimal [&_ol]:space-y-2 [&_ol]:pl-6 [&_ul]:list-disc [&_ul]:space-y-1 [&_ul]:pl-6 [&_a]:text-brand-text [&_a]:underline">
            <ReactMarkdown skipHtml components={{a:({href,children})=><a href={href} target="_blank" rel="noreferrer">{children}</a>}}>
                {body}
            </ReactMarkdown>
        </div>
    </details>;
}

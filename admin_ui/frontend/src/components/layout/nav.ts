import { createElement, type ComponentType } from 'react';
import {
    Activity,
    BookOpen,
    ArrowUpCircle,
    CalendarClock,
    Code,
    Coffee,
    Container,
    ExternalLink,
    FileText,
    Globe,
    HardDrive,
    Heart,
    HelpCircle,
    History,
    LayoutDashboard,
    Phone,
    Radio,
    Server,
    Sliders,
    Terminal,
    Users,
    Workflow,
    Wrench,
    Zap,
} from 'lucide-react';
import { KOFI_URL, SPONSORS_URL } from '../../config/donation';

export type NavAccess = { isAdmin: boolean; capabilities: readonly string[] };
export interface NavItem {
    label: string;
    path: string;
    icon: ComponentType<{className?: string; size?: number | string; 'aria-hidden'?: boolean | 'true' | 'false'}>;
    required: 'admin' | 'public' | 'calls.read' | 'config.read';
    external?: boolean;
    ariaLabel?: string;
    keywords?: string[];
    section?: string;
}
export interface NavGroup {
    title: string;
    collapsible: boolean;
    items: NavItem[];
}
export const topologyPage: NavItem = {
    label: 'Live Topology', path: '/?view=topology', icon: Activity, required: 'config.read',
    keywords: ['CPU', 'memory', 'disk', 'ARI', 'directories'],
};

function AvaBotIcon(props: {className?: string; size?: number | string; 'aria-hidden'?: boolean | 'true' | 'false'}) {
 const {size=16,...rest}=props;
 return createElement('img', {...rest,width:size,height:size,src:'/mascot_transparent.png',alt:''});
}
export const NAV: NavGroup[] = [
 {title:'Overview',collapsible:false,items:[
  {label:'Dashboard',path:'/',icon:LayoutDashboard,required:'config.read'},
  {label:'Call history',path:'/history',icon:Phone,required:'calls.read'},
  {label:'Call scheduling',path:'/scheduling',icon:CalendarClock,required:'admin'},
  {label:'Setup',path:'/setup',icon:Zap,required:'admin'},
 ]},
 {title:'Configuration',collapsible:false,items:[
  {label:'Agents',path:'/agents',icon:Users,required:'config.read'},
  {label:'Providers',path:'/providers',icon:Server,required:'config.read'},
  {label:'Pipelines',path:'/pipelines',icon:Workflow,required:'admin'},
  {label:'Tools',path:'/tools',icon:Wrench,required:'admin'},
  {label:'Knowledge',path:'/knowledge',icon:BookOpen,required:'config.read'},
  {label:'AVA Bot',path:'/ava-bot',icon:AvaBotIcon,required:'admin'},
  {label:'Models',path:'/models',icon:HardDrive,required:'admin'},
  {label:'Audio transport',path:'/transport',icon:Radio,required:'admin'},
  {label:'Audio profiles',path:'/profiles',icon:Sliders,required:'admin'},
  {label:'Call recording',path:'/call-recording',icon:Phone,required:'admin'},
  {label:'Voice activity detection',path:'/vad',icon:Activity,required:'admin'},
  {label:'Streaming',path:'/streaming',icon:Zap,required:'admin'},
 ]},
 {title:'System',collapsible:true,items:[
  {label:'Environment',path:'/env',icon:Globe,required:'admin'},
  {label:'Docker',path:'/docker',icon:Container,required:'admin'},
  {label:'Updates',path:'/updates',icon:ArrowUpCircle,required:'admin'},
  {label:'Logs',path:'/logs',icon:FileText,required:'admin'},
  {label:'Users',path:'/users',icon:Users,required:'admin'},
  {label:'Change history',path:'/changes',icon:History,required:'config.read'},
 ]},
 {title:'Developer',collapsible:true,items:[
  {label:'Raw configuration',path:'/yaml',icon:Code,required:'admin',section:'Danger Zone'},
  {label:'Terminal',path:'/terminal',icon:Terminal,required:'admin'},
 ]},
 {title:'Support',collapsible:false,items:[
  {label:'Help',path:'/help',icon:HelpCircle,required:'admin',keywords:['docs','faq']},
  {label:'API Docs',path:'/docs',icon:ExternalLink,required:'public',external:true},
  {label:'Support on Ko-fi',path:KOFI_URL,icon:Coffee,required:'public',external:true,ariaLabel:'Support AVA on Ko-fi'},
  {label:'Sponsor',path:SPONSORS_URL,icon:Heart,required:'public',external:true,ariaLabel:'Sponsor AVA on GitHub'},
 ]},
];

export function visibleItem(item: NavItem, access: NavAccess) {
    if (item.required === 'admin') return access.isAdmin;
    return access.isAdmin || item.required === 'public' || access.capabilities.includes(item.required);
}

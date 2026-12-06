// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent,render,screen} from '@testing-library/react';
import {expect,it,vi} from 'vitest';
import SavedAgentActions from './SavedAgentActions';
vi.mock('./AgentFileActions',()=>({ExportAgentButton:()=> <button>Export fixture</button>}));
vi.mock('./TestAgentModal',()=>({default:({onClose}:{onClose:()=>void})=><div role="dialog"><button onClick={onClose}>Close test</button></div>}));
const agent={slug:'desk',display_name:'Desk'};
it('keeps export visible by default for existing editor callers',()=>{render(<SavedAgentActions agent={agent}/>);expect(screen.getByRole('button',{name:'Export fixture'})).toBeVisible();});
it('allows the directory to place export in its overflow while retaining Talk',()=>{render(<SavedAgentActions agent={agent} showExport={false}/>);expect(screen.queryByRole('button',{name:'Export fixture'})).toBeNull();fireEvent.click(screen.getByRole('button',{name:'Test saved agent Desk'}));expect(screen.getByRole('dialog')).toBeVisible();fireEvent.click(screen.getByRole('button',{name:'Close test'}));expect(screen.queryByRole('dialog')).toBeNull();});

import {useState} from 'react';
import {Button} from '../ui';
import {ExportAgentButton} from './AgentFileActions';
import TestAgentModal from './TestAgentModal';

export default function SavedAgentActions({agent,showExport=true}:{agent:{slug:string;display_name:string};showExport?:boolean}) {
    const [testing,setTesting]=useState(false);
    return <><Button variant="secondary" aria-label={'Test saved agent '+agent.display_name} onClick={()=>setTesting(true)}>Talk to it</Button>
        {showExport && <ExportAgentButton slug={agent.slug} displayName={agent.display_name}/>}
        {testing && <TestAgentModal subject={agent} onClose={()=>setTesting(false)}/>}
    </>;
}

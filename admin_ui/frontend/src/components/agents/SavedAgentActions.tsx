import {useState} from 'react';
import {Button} from '../ui';
import TestAgentModal from './TestAgentModal';

export default function SavedAgentActions({agent}:{agent:{slug:string;display_name:string}}) {
    const [testing,setTesting]=useState(false);
    return <><Button variant="secondary" aria-label={'Test saved agent '+agent.display_name} onClick={()=>setTesting(true)}>Talk to it</Button>
        {testing && <TestAgentModal subject={agent} onClose={()=>setTesting(false)}/>}
    </>;
}

// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {render,screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {expect,it,vi} from 'vitest';
import {SystemSummaryCard} from './SystemSummaryCard';
it('shows the grant-aware Knowledge warning and exact repair through Home health even without setup checklist',()=>{
    render(<MemoryRouter><SystemSummaryCard health={{state:'ready',components:[],checks:[{id:'knowledge_engine_image',title:'Knowledge during calls',status:'warn',detail:'The Agent’s reference notes are unavailable.',fix:'When no calls are active, run docker compose up -d --build ai_engine.',source:'Engine'}]}} failed={false} isAdmin={false} onRecovered={vi.fn()}/></MemoryRouter>);
    expect(screen.getByRole('region',{name:'Knowledge during calls'})).toHaveTextContent('reference notes are unavailable');
    expect(screen.getByText(/docker compose up -d --build ai_engine/)).toBeVisible();
});

// @vitest-environment jsdom
import {render,screen} from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import {MemoryRouter,useLocation} from 'react-router-dom';
import {expect,it,vi} from 'vitest';
import {ApplicationRoutes} from '../App';
vi.mock('axios',()=>({default:{get:vi.fn(async()=>({data:{configured:true}}))}}));
vi.mock('../auth/AuthContext',async actual=>({...await actual<typeof import('../auth/AuthContext')>(),useAuth:()=>({user:{username:'fixture',role:'admin'},isAdmin:true,isAuthenticated:true,token:'fixture',capabilities:['config.read']})}));
vi.mock('../components/layout/AppShell',()=>({default:({children}:{children:React.ReactNode})=>children}));
vi.mock('./ToolsPage',()=>({default:function ToolsRouteProbe(){const l=useLocation();return <output aria-label="Tools route">{l.pathname+l.search}</output>;}}));
it.each(['/tools?tab=mcp','/mcp'])('routes %s through the unified Tools page',async path=>{render(<MemoryRouter initialEntries={[path]}><ApplicationRoutes/></MemoryRouter>);expect(await screen.findByLabelText('Tools route')).toHaveTextContent('/tools?tab=mcp');});

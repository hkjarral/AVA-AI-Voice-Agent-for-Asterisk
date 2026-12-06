import {useEffect,useState} from 'react';
import axios from 'axios';
import {useAuth} from '../../auth/AuthContext';
import {useQuery,useQueryStore} from '../../lib/query';
import {Button} from '../../components/ui';
import {AlertsCard} from './AlertsCard';
import type {Alert} from './types';
/** The moved alert list retains its own read, refresh and administrator acknowledgement. */
export function TopologyAlerts(){
 const {isAdmin,capabilities}=useAuth();
 const allowed=isAdmin||capabilities.includes('config.read');
 const store=useQueryStore();
 const [busy,setBusy]=useState(false),[error,setError]=useState('');
 const query=useQuery<{alerts:Alert[]}>('home/alerts',async()=>{
  const {data}=await axios.get('/api/alerts?limit=6',{timeout:10_000});
  if(!Array.isArray(data?.alerts))throw Error('Alerts unavailable');
  return data;
 },{enabled:allowed,staleMs:15_000});
 useEffect(()=>{const refresh=()=>{if(!document.hidden)store.refreshStale(['home/alerts'],15_000);};const timer=window.setInterval(refresh,60_000);document.addEventListener('visibilitychange',refresh);return()=>{window.clearInterval(timer);document.removeEventListener('visibilitychange',refresh);};},[store]);
 async function acknowledge(id:string){
  if(!isAdmin||busy)return;
  setBusy(true);setError('');
  try{await axios.post('/api/alerts/'+encodeURIComponent(id)+'/acknowledge');store.invalidate(['home/alerts','home/system']);}
  catch{setError('Could not acknowledge this alert.');}
  finally{setBusy(false);}
 }
 if(!allowed)return null;
 return <div className="space-y-2">{query.loading&&!query.data&&<p role="status">Loading alerts…</p>}{!!query.error&&<div role="alert" className="flex items-center gap-2 text-sm">Alerts could not be refreshed.<Button size="sm" variant="secondary" onClick={()=>void query.refetch()}>Retry alerts</Button></div>}{error&&<p role="alert" className="text-sm text-danger">{error}</p>}{query.data&&<AlertsCard rows={query.data.alerts} canEdit={isAdmin} busy={busy} acknowledge={id=>void acknowledge(id)}/>}</div>;
}

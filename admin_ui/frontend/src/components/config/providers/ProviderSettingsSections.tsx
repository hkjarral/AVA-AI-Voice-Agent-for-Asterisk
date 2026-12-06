import {createContext, useContext, type ReactNode} from 'react';
export type ProviderSettingsTab='connection'|'models'|'audio'|'advanced';
const SettingsTab=createContext<ProviderSettingsTab|'all'>('all');
export function ProviderSettingsSections({settingsTab='all',children}:{settingsTab?:ProviderSettingsTab|'all';children:ReactNode}) {
 return <SettingsTab.Provider value={settingsTab}>{children}</SettingsTab.Provider>;
}
export function ProviderFormSection({tab,children}:{tab:ProviderSettingsTab;children:ReactNode}) {
 const active=useContext(SettingsTab);
 return <div hidden={active!=='all'&&active!==tab} className={active==='all'||active===tab?'contents':undefined}>{children}</div>;
}

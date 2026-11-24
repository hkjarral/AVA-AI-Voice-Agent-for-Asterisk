import { useEffect, useRef, useSyncExternalStore } from 'react';
import {useBlocker} from 'react-router-dom';
import {hasActiveSave, hasPendingSettings, hasSettingsForm, subscribeSettingsForms} from '../hooks/settingsNavigation';
import {useConfirmDialog} from '../hooks/useConfirmDialog';

export default function SettingsNavigationGuard() {
    const mounted = useSyncExternalStore(subscribeSettingsForms, hasSettingsForm, hasSettingsForm);
    return mounted ? <SettingsBlocker/> : null;
}

function SettingsBlocker() {
    const {confirm} = useConfirmDialog();
    const blocker = useBlocker(hasPendingSettings);
    const prompted = useRef(false);
    useEffect(() => {
        if (blocker.state !== 'blocked' || prompted.current) return;
        if (hasActiveSave()) { blocker.reset(); return; }
        prompted.current = true;
        void confirm({title:'Discard unsaved changes?', description:'Your settings have not been saved.',
            confirmText:'Discard changes', cancelText:'Keep editing', variant:'destructive'})
            .then(discard => {
                prompted.current = false;
                if (discard && !hasActiveSave()) blocker.proceed(); else blocker.reset();
            });
    }, [blocker,confirm]);
    return null;
}

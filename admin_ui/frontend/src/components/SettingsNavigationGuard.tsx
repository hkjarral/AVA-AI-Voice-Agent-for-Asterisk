import { useEffect, useRef, useSyncExternalStore } from 'react';
import {useBlocker, type Location} from 'react-router-dom';
import {hasActiveSave, hasPendingSettings, hasSettingsForm, preservesPendingSections, subscribeSettingsForms} from '../hooks/settingsNavigation';
import {useConfirmDialog} from '../hooks/useConfirmDialog';

export default function SettingsNavigationGuard() {
    const mounted = useSyncExternalStore(subscribeSettingsForms, hasSettingsForm, hasSettingsForm);
    return mounted ? <SettingsBlocker/> : null;
}

function staysInForm(current: Location, next: Location) {
    if (current.pathname !== next.pathname) return false;
    const retained = (search: string) => {
        const params = new URLSearchParams(search);
        params.delete('tab');
        params.delete('section');
        params.sort();
        return params.toString();
    };
    return retained(current.search) === retained(next.search);
}

function SettingsBlocker() {
    const {confirm} = useConfirmDialog();
    const blocker = useBlocker(({currentLocation, nextLocation}) => hasPendingSettings() && !(preservesPendingSections() && staysInForm(currentLocation, nextLocation)));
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

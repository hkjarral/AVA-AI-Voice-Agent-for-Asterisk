import { useEffect, useLayoutEffect, useState, type PropsWithChildren } from 'react';
import {useAuth} from '../auth/AuthContext';
import {QueryContext, QueryStore} from '../lib/query';
import {invalidateConfigYaml} from '../utils/configCache';

function Session({children}: PropsWithChildren) {
    const [store] = useState(() => new QueryStore());
    const [ready,setReady] = useState(false);
    // Legacy editable YAML drafts also share an in-memory cache. Discard it
    // before the first child of the replacement identity can seed its state.
    useLayoutEffect(() => { invalidateConfigYaml(); setReady(true); }, []);
    useEffect(() => () => store.clear(), [store]);
    return <QueryContext.Provider value={store}>{ready && children}</QueryContext.Provider>;
}

export default function QuerySessionBoundary({children}: PropsWithChildren) {
    const {token, user, capabilities, isAdmin} = useAuth();
    const identity = JSON.stringify([token, user?.username, isAdmin, [...(capabilities ?? [])].sort()]);
    return <Session key={identity}>{children}</Session>;
}

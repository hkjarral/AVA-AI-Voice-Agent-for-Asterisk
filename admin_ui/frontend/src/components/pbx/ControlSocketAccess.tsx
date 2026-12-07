export type SocketDetection = {
    reason?: string;
    version?: string | null;
    socket?: string;
    socket_uid?: number | null;
    socket_gid?: number | null;
    socket_mode?: number | null;
};

const defaultSocket = '/run/asterisk/asterisk.ctl';

function SocketAdvice({result}: {result: SocketDetection}) {
    const {reason, version, socket = defaultSocket, socket_uid: uid, socket_gid: gid, socket_mode: mode} = result;
    const hasIdentity = typeof uid === 'number' && uid > 0 && typeof gid === 'number' && gid > 0;

    if (reason === 'remote_host') {
        return <p>Asterisk is on another host. Use the ARI checks below to verify the remote connection.</p>;
    }
    if (reason === 'socket_identity_changed') {
        return <p>The socket reported different Asterisk settings across two checks. Verify the configured socket and select <strong>Run detection again</strong>.</p>;
    }
    if (hasIdentity && version) {
        return <p>Asterisk answered the helper running as user ID {uid} and group ID {gid}.
            {typeof mode === 'number' && ' Socket permissions: ' + mode.toString(8).padStart(4, '0') + '.'}</p>;
    }
    if (['admin_image_unavailable', 'helper_package_missing', 'helper_unavailable'].includes(reason ?? '')) {
        return <p>AVA could not run the local helper. Verify that Docker can inspect the running Admin container and that its image includes the PBX helper, then run detection again.</p>;
    }
    return <>
        {reason === 'unsafe_socket_identity' ? <p>AVA could not verify an unprivileged socket owner and group.</p> :
            reason === 'socket_unavailable' ? <p>AVA could not find a usable control socket on this host.</p> :
            <p>The control socket did not answer the helper’s Asterisk check.</p>}
        <ol className="list-decimal space-y-1 pl-5">
            <li>{socket === defaultSocket ?
                <>Check the socket on the Asterisk host with <code>test -S /run/asterisk/asterisk.ctl &amp;&amp; ls -ln /run/asterisk/asterisk.ctl</code>.</> :
                <>Check that the configured path <code>{socket}</code> is the running Asterisk instance’s Unix control socket.</>}</li>
            <li>Check the account running Asterisk with <code>ps -C asterisk -o user,group</code>.
                {hasIdentity && typeof mode === 'number' && (mode & 0o200) === 0 ?
                    socket === defaultSocket ?
                        <> If the account and socket owner match, run <code>sudo python3 scripts/pbx_socket_readiness.py --apply-fixes</code> from the AVA checkout on that host, then check its report.</> :
                        ' If the account and socket owner match, ask the host administrator to grant that owner write access to this custom socket.' :
                    ' On hosts using the asterisk account, an administrator can test its access with sudo -u asterisk asterisk -rx "core show version".'}</li>
            <li>Return to Asterisk setup and select <strong>Run detection again</strong>.</li>
        </ol>
    </>;
}

export function ControlSocketAccess({result}: {result?: SocketDetection}) {
    if (!result) return null;
    return <section className="space-y-2 rounded border p-3" aria-label="Local Asterisk control access">
        <h3 className="font-semibold">Local Asterisk control access</h3>
        <SocketAdvice result={result}/>
    </section>;
}

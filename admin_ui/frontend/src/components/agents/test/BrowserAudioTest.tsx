import HelpTooltip from '../../ui/HelpTooltip';
import ReactMarkdown from 'react-markdown';
import steps from '../../../content/browser-audio.md?raw';
import { useEffect, useRef, useState } from 'react';
import { Button } from '../../ui';
import type { TestSubject } from '../TestAgentModal';

type Phase = 'idle' | 'starting' | 'active';
type Props = {
    subject: TestSubject;
    route: { selector: string; value: string } | null;
    onType: () => void;
};
type Session = {
    ctx: AudioContext;
    stream?: MediaStream;
    input?: MediaStreamAudioSourceNode;
    worklet?: AudioWorkletNode;
    socket?: WebSocket;
    playing: Set<AudioBufferSourceNode>;
    next: number;
    active: boolean;
};

function flush(session: Session) {
    for (const node of session.playing) node.stop();
    session.playing.clear();
    session.next = 0;
}
function release(session: Session) {
    session.active = false;
    if (session.socket?.readyState === WebSocket.OPEN)
        session.socket.send(JSON.stringify({ type: 'stop' }));
    session.socket?.close();
    session.stream?.getTracks().forEach(track => track.stop());
    session.worklet?.disconnect();
    session.input?.disconnect();
    flush(session);
    void session.ctx.close().catch(() => {});
}
function play(session: Session, data: ArrayBuffer) {
    if (!data.byteLength || data.byteLength % 2 || data.byteLength > 8192) return;
    const ctx = session.ctx;
    if (session.next - ctx.currentTime > 0.4) return;
    const input = new DataView(data);
    const buffer = ctx.createBuffer(1, data.byteLength / 2, 16000);
    const samples = buffer.getChannelData(0);
    for (let i = 0; i < samples.length; i++) samples[i] = input.getInt16(i * 2, true) / 32768;
    const node = ctx.createBufferSource();
    node.buffer = buffer;
    node.connect(ctx.destination);
    node.onended = () => {
        session.playing.delete(node);
        node.disconnect();
    };
    session.playing.add(node);
    const start = Math.max(ctx.currentTime, session.next);
    node.start(start);
    session.next = start + buffer.duration;
}

export default function BrowserAudioTest({ subject, route, onType }: Props) {
    const current = useRef<Session | null>(null);
    const [phase, setPhase] = useState<Phase>('idle');
    const [reason, setReason] = useState('');
    const [level, setLevel] = useState(0);
    const [seconds, setSeconds] = useState(0);
    const [audioOverflow, setAudioOverflow] = useState(false);
    const [provider, setProvider] = useState('');
    const [trace, setTrace] = useState<{ label: string; ms: number }[]>([]);
    const [tools, setTools] = useState<string[]>([]);
    useEffect(
        () => () => {
            const s = current.current;
            current.current = null;
            if (s) release(s);
        },
        []
    );
    useEffect(() => {
        if (phase !== 'active') return;
        const began = performance.now();
        const id = window.setInterval(
            () => setSeconds(Math.floor((performance.now() - began) / 1000)),
            500
        );
        return () => window.clearInterval(id);
    }, [phase]);
    function stop(message = '') {
        const session = current.current;
        current.current = null;
        if (session) release(session);
        setPhase('idle');
        setLevel(0);
        setReason(message);
    }
    async function start() {
        if (current.current) return;
        setReason('');
        setSeconds(0);
        setAudioOverflow(false);
        setTrace([]);
        setTools([]);
        setProvider('');
        setPhase('starting');
        let session: Session | undefined;
        try {
            const ctx = new AudioContext();
            session = { ctx, playing: new Set(), next: 0, active: false };
            const s = session;
            current.current = s;
            await ctx.resume();
            if (current.current !== s) return;
            const stream = await navigator.mediaDevices.getUserMedia({
                audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
            });
            if (current.current !== s) {
                stream.getTracks().forEach(track => track.stop());
                return;
            }
            s.stream = stream;
            await ctx.audioWorklet.addModule(new URL('./capture-worklet.js', import.meta.url).href);
            if (current.current !== s) return;
            s.input = ctx.createMediaStreamSource(stream);
            s.worklet = new AudioWorkletNode(ctx, 'browser-test-capture', {
                numberOfInputs: 1,
                numberOfOutputs: 0,
            });
            s.input.connect(s.worklet);
            const saved = 'slug' in subject;
            const path = saved
                ? `/api/agents/${encodeURIComponent(subject.slug)}/test/audio`
                : '/api/agents/test/audio';
            const url = new URL(path, window.location.href);
            url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
            const socket = new WebSocket(url);
            s.socket = socket;
            socket.binaryType = 'arraybuffer';
            socket.onopen = () => {
                if (current.current !== s) return;
                socket.send(
                    JSON.stringify({
                        type: 'start',
                        token: localStorage.getItem('token'),
                        ...(!saved && { agent: { draft: subject.draft } }),
                        route,
                    })
                );
            };
            socket.onmessage = event => {
                if (current.current !== s) return;
                if (event.data instanceof ArrayBuffer) {
                    play(s, event.data);
                    return;
                }
                try {
                    const info = JSON.parse(event.data);
                    switch (info.type) {
                        case 'start':
                            s.active = true;
                            setPhase('active');
                            break;
                        case 'audio_overflow':
                            setAudioOverflow(true);
                            break;
                        case 'interrupt':
                            flush(s);
                            break;
                        case 'error':
                            stop(String(info.reason));
                            break;
                        case 'provider':
                            setProvider(
                                `${info.provider} · ${info.model}${info.verified ? '' : ' · Not verified for browser test'}`
                            );
                            break;
                        case 'trace':
                            setTrace(items => [
                                ...items.slice(-11),
                                { label: String(info.detail), ms: Number(info.ms) },
                            ]);
                            break;
                        case 'would_call':
                            setTools(items => [...items.slice(-11), String(info.tool)]);
                            break;
                    }
                } catch {
                    stop('The engine returned an invalid audio event.');
                }
            };
            socket.onclose = () => {
                if (current.current === s) stop('The audio test connection closed.');
            };
            socket.onerror = () => {
                if (current.current === s) stop('The audio test could not connect.');
            };
            let lastMeter = 0;
            s.worklet.port.onmessage = event => {
                if (current.current !== s || !s.active || socket.readyState !== WebSocket.OPEN)
                    return;
                if (socket.bufferedAmount < 12800) socket.send(event.data.pcm);
                const now = performance.now();
                if (now - lastMeter > 100) {
                    setLevel(event.data.peak);
                    lastMeter = now;
                }
            };
        } catch (err) {
            if (session && current.current !== session) return;
            const name = (err as { name?: string }).name;
            stop(
                name === 'NotAllowedError'
                    ? 'Microphone access was denied. Allow microphone access in your browser to try again.'
                    : name === 'NotFoundError'
                      ? 'No microphone was found. Connect a microphone to try again.'
                      : 'The browser could not start the microphone or audio connection.'
            );
        }
    }
    const secure = window.isSecureContext;
    return (
        <section aria-label="Browser audio test" className="space-y-3 text-sm">
            <p>
                Talk through your browser’s microphone. No phone call is placed and tools are
                simulated. This test does not measure phone audio quality or telephony behaviour.
            </p>
            <details className="rounded-md border p-3 text-sm"><summary className="cursor-pointer font-medium">Set up your microphone for a browser test</summary>
                <div className="mt-3 space-y-3 [&_ol]:list-decimal [&_ol]:space-y-2 [&_ol]:pl-6 [&_ul]:list-disc [&_ul]:pl-6 [&_a]:underline"><ReactMarkdown>{steps}</ReactMarkdown></div>
            </details>
            <p>Use headphones to reduce echo.</p>
            {!secure ? (
                <p>
                    Browsers only allow the microphone over HTTPS or on localhost.{' '}
                    <a
                        className="underline"
                        href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/main/docs/ADMIN_UI_GUIDE.md#enable-https-for-browser-audio"
                    >
                        Enable HTTPS for browser audio
                    </a>
                </p>
            ) : !navigator.mediaDevices?.getUserMedia ? (
                <p>Microphone capture is unavailable in this browser.</p>
            ) : phase === 'idle' ? (
                <Button onClick={() => void start()}>Start</Button>
            ) : (
                <Button variant="secondary" onClick={() => stop()}>
                    Stop
                </Button>
            )}
            {audioOverflow && <p role="status">The audio buffer reached 60 seconds. Part of the reply was skipped.</p>}
            {phase === 'starting' && <p role="status">Connecting microphone and agent…</p>}
            {phase === 'active' && (
                <div className="flex items-center gap-4">
                    <div  className="flex items-center gap-1"><label>
                        Input level <meter min={0} max={1} value={level} />
                    </label><HelpTooltip ariaLabel="Help for this setting" content="Microphone sound level during this browser test."/></div>
                    <span aria-label="Elapsed time">
                        {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, '0')}
                    </span>
                </div>
            )}
            {reason && <p role="alert">{reason}</p>}
            {provider && <p>{provider}</p>}
            {trace.length > 0 && (
                <section aria-label="Audio timing trace">
                    <h3>Timing trace</h3>
                    {trace.map((row, i) => (
                        <p key={i}>
                            {row.label} · {row.ms} ms
                        </p>
                    ))}
                </section>
            )}
            {tools.map((tool, i) => (
                <p key={i}>Would have called {tool}</p>
            ))}
            <Button variant="secondary" onClick={onType}>
                Use typed test
            </Button>
        </section>
    );
}

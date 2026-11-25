// @vitest-environment jsdom
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import BrowserAudioTest from './BrowserAudioTest';

const getUserMedia = vi.fn();
const stopTrack = vi.fn();
const useType = vi.fn();
const closeContext = vi.fn().mockResolvedValue(undefined);
const sockets: FakeSocket[] = [];
class FakeSocket {
    static OPEN = 1;
    readyState = 1;
    bufferedAmount = 0;
    send = vi.fn();
    close = vi.fn();
    onopen: (() => void) | null = null;
    onmessage: ((ev: { data: string }) => void) | null = null;
    constructor() {
        sockets.push(this);
    }
}
class Context {
    sampleRate = 48000;
    destination = {};
    audioWorklet = { addModule: vi.fn().mockResolvedValue(undefined) };
    createMediaStreamSource() {
        return { connect: vi.fn(), disconnect: vi.fn() };
    }
    resume = vi.fn().mockResolvedValue(undefined);
    close = closeContext;
}
class Worklet {
    port = { onmessage: null };
    connect = vi.fn();
    disconnect = vi.fn();
}
const show = () =>
    render(
        <BrowserAudioTest
            subject={{ slug: 'demo', display_name: 'Demo' }}
            route={null}
            onType={useType}
        />
    );
beforeEach(() => {
    sockets.length = 0;
    vi.stubGlobal('isSecureContext', true);
    vi.stubGlobal('WebSocket', FakeSocket);
    vi.stubGlobal('AudioContext', Context);
    vi.stubGlobal('AudioWorkletNode', Worklet);
    Object.defineProperty(navigator, 'mediaDevices', {
        configurable: true,
        value: { getUserMedia },
    });
    getUserMedia.mockResolvedValue({ getTracks: () => [{ stop: stopTrack }] });
});
afterEach(() => {
    vi.unstubAllGlobals();
    vi.clearAllMocks();
});
it('explains plain HTTP and retains an action to type', () => {
    vi.stubGlobal('isSecureContext', false);
    show();
    expect(screen.getByText(/only allow the microphone over HTTPS or on localhost/i)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Start' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Use typed test' }));
    expect(useType).toHaveBeenCalled();
});
it.each([
    ['NotAllowedError', 'Microphone access was denied'],
    ['NotFoundError', 'No microphone was found'],
])('explains %s and releases the audio context', async (name, reason) => {
    getUserMedia.mockRejectedValue(new DOMException('test', name));
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Start' }));
    expect(await screen.findByText(new RegExp(reason))).toBeTruthy();
    expect(closeContext).toHaveBeenCalled();
});
it('starts on a user gesture and releases the microphone and socket when closed', async () => {
    const view = show();
    expect(getUserMedia).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Start' }));
    await waitFor(() => expect(sockets).toHaveLength(1));
    const [socket] = sockets;
    act(() => socket.onopen?.());
    expect(getUserMedia).toHaveBeenCalledWith({
        audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
    });
    expect(socket.send).toHaveBeenCalledTimes(1);
    view.unmount();
    expect(stopTrack).toHaveBeenCalled();
    expect(closeContext).toHaveBeenCalled();
    expect(socket.send).toHaveBeenCalledWith(JSON.stringify({ type: 'stop' }));
    expect(socket.close).toHaveBeenCalled();
});

it('announces truncated audio without ending the session', async () => {
    show();
    fireEvent.click(screen.getByRole('button', { name: 'Start' }));
    await waitFor(() => expect(sockets).toHaveLength(1));
    const [socket] = sockets;
    act(() => {
        socket.onmessage?.({ data: '{"type":"start"}' } as MessageEvent);
        socket.onmessage?.({ data: '{"type":"audio_overflow"}' } as MessageEvent);
    });
    expect(await screen.findByText(/part of the reply was skipped/i)).toBeTruthy();
    expect(socket.close).not.toHaveBeenCalled();
});
it('shows dated step-by-step secure origin, browser permission and input checks before prompting for access',()=>{
    show();
    const guide=screen.getByText('Set up your microphone for a browser test',{selector:'summary'}).closest('details')!;
    expect(guide.querySelectorAll('ol li').length).toBeGreaterThan(5);
    expect(guide.textContent).toMatch(/Checked on/);
    expect(guide.textContent).toContain('Input level');
    expect(guide.textContent).toContain('localhost');
    expect(getUserMedia).not.toHaveBeenCalled();
});

// Downsample the input using a fractional box filter, preserving phase across
// AudioWorklet render blocks. Emit 20 ms mono little-endian PCM frames.
class BrowserTestCapture extends AudioWorkletProcessor {
    constructor() {
        super();
        this.ratio = sampleRate / 16000;
        this.left = this.ratio;
        this.accumulator = 0;
        this.frame = new DataView(new ArrayBuffer(640));
        this.position = 0;
        this.peak = 0;
    }
    process(inputs) {
        const input = inputs[0]?.[0];
        if (!input) return true;
        for (const value of input) {
            let remaining = 1;
            while (remaining > 1e-8) {
                const used = Math.min(remaining, this.left);
                this.accumulator += used * value;
                remaining -= used;
                this.left -= used;
                if (this.left > 1e-8) continue;
                const sample = Math.max(-1, Math.min(1, this.accumulator / this.ratio));
                this.peak = Math.max(this.peak, Math.abs(sample));
                this.frame.setInt16(
                    this.position,
                    Math.round(sample * (sample < 0 ? 32768 : 32767)),
                    true
                );
                this.position += 2;
                this.left = this.ratio;
                this.accumulator = 0;
                if (this.position === 640) {
                    this.port.postMessage({ pcm: this.frame.buffer, peak: this.peak }, [
                        this.frame.buffer,
                    ]);
                    this.frame = new DataView(new ArrayBuffer(640));
                    this.position = 0;
                    this.peak = 0;
                }
            }
        }
        return true;
    }
}
registerProcessor('browser-test-capture', BrowserTestCapture);

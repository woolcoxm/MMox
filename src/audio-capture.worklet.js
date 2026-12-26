// Runs on the audio render thread. Downsamples the microphone to 16 kHz,
// packs 512-sample frames as PCM16, and posts them to the main thread.
class MoxCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.targetRate = 16000;
    this.ratio = sampleRate / this.targetRate;
    this.out = new Int16Array(512);
    this.outLen = 0;
    this.phase = 0;
    this.prev = 0;
    this.havePrev = false;
    this.peak = 0;
    this.sumSq = 0;
    this.powerN = 0;
    this.port.onmessage = (event) => {
      if (event.data === 'reset') {
        this.outLen = 0;
        this.peak = 0;
        this.sumSq = 0;
        this.powerN = 0;
      }
    };
  }

  emit(sample) {
    const clipped = Math.max(-1, Math.min(1, sample));
    this.out[this.outLen++] = clipped < 0 ? Math.round(clipped * 32768) : Math.round(clipped * 32767);
    const abs = Math.abs(clipped);
    if (abs > this.peak) this.peak = abs;
    this.sumSq += clipped * clipped;
    this.powerN++;
    if (this.outLen === this.out.length) {
      const frame = this.out.slice();
      const rms = this.powerN ? Math.sqrt(this.sumSq / this.powerN) : 0;
      // Smooth, speech-oriented meter value. Kept small enough to be cheap.
      const level = Math.min(1, Math.sqrt(rms * 7 + this.peak * 0.08));
      try {
        this.port.postMessage({ samples: frame.buffer, level }, [frame.buffer]);
      } catch {
        // The audio node may be shutting down.
      }
      this.outLen = 0;
      this.peak = 0;
      this.sumSq = 0;
      this.powerN = 0;
    }
  }

  process(inputs) {
    const input = inputs[0];
    if (!input || !input.length) return true;
    const channel = input[0];
    if (!channel || !channel.length) return true;

    if (Math.abs(this.ratio - 1) < 0.0001) {
      for (let i = 0; i < channel.length; i++) this.emit(channel[i]);
      return true;
    }

    // Streaming linear-interpolation resampler. On Windows the AudioContext
    // is normally created at 16 kHz, so this path is rarely used; it is the
    // fallback if a browser insists on another device rate.
    for (let i = 0; i < channel.length; i++) {
      const x = channel[i];
      if (!this.havePrev) {
        this.prev = x;
        this.havePrev = true;
        this.phase = 0;
      }
      while (this.phase < 1) {
        this.emit(this.prev + (x - this.prev) * this.phase);
        this.phase += this.ratio;
      }
      this.phase -= 1;
      this.prev = x;
    }
    return true;
  }
}

registerProcessor('mox-capture', MoxCaptureProcessor);


// Browser-side audio plumbing: microphone capture and gapless TTS playback.
(function () {
  'use strict';

  class Capture {
    constructor({ onFrame } = {}) {
      this.onFrame = onFrame || (() => {});
      this.stream = null;
      this.ctx = null;
      this.node = null;
      this.source = null;
      this.sink = null;
      this.active = false;
      this.settings = {};
    }

    async start() {
      if (this.active) return;
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
        video: false,
      });
      let ctx = null;
      try {
        // A 16 kHz context gives the worklet and Whisper the same sample rate.
        ctx = new AudioContext({ sampleRate: 16000, latencyHint: 'interactive' });
        await ctx.audioWorklet.addModule(new URL('./audio-capture.worklet.js', location.href).href);
        const node = new AudioWorkletNode(ctx, 'mox-capture', {
          numberOfInputs: 1,
          numberOfOutputs: 1,
          outputChannelCount: [1],
        });
        const source = ctx.createMediaStreamSource(stream);
        const sink = ctx.createGain();
        sink.gain.value = 0; // pull the worklet without playing the microphone back
        source.connect(node);
        node.connect(sink);
        sink.connect(ctx.destination);
        node.port.onmessage = (event) => {
          if (event.data && event.data.samples) this.onFrame(event.data.samples, event.data.level || 0);
        };
        if (ctx.state === 'suspended') await ctx.resume();
        this.stream = stream;
        this.ctx = ctx;
        this.node = node;
        this.source = source;
        this.sink = sink;
        this.active = true;
        const track = stream.getAudioTracks()[0];
        this.settings = track && track.getSettings ? track.getSettings() : {};
      } catch (error) {
        try {
          stream.getTracks().forEach((t) => t.stop());
        } catch {}
        if (ctx) {
          try {
            await ctx.close();
          } catch {}
        }
        throw error;
      }
    }

    stop() {
      this.active = false;
      try {
        if (this.node) this.node.port.onmessage = null;
      } catch {}
      try {
        if (this.stream) this.stream.getTracks().forEach((t) => t.stop());
      } catch {}
      try {
        if (this.node) this.node.disconnect();
        if (this.source) this.source.disconnect();
        if (this.sink) this.sink.disconnect();
        if (this.ctx) this.ctx.close();
      } catch {}
      this.stream = null;
      this.ctx = null;
      this.node = null;
      this.source = null;
      this.sink = null;
    }
  }

  class Player {
    constructor({ onPlaybackEnded, onFirstScheduled } = {}) {
      this.onPlaybackEnded = onPlaybackEnded || (() => {});
      this.onFirstScheduled = onFirstScheduled || (() => {});
      this.ctx = new AudioContext({ latencyHint: 'interactive' });
      this.master = this.ctx.createGain();
      this.master.gain.value = 1;
      this.analyser = this.ctx.createAnalyser();
      this.analyser.fftSize = 1024;
      this.analyser.smoothingTimeConstant = 0.65;
      this.master.connect(this.analyser);
      this.analyser.connect(this.ctx.destination);
      this.sources = new Set();
      this.activeGen = null;
      this.sampleRate = 24000;
      this.nextTime = 0;
      this.scheduledThrough = 0;
      this.serverEndGen = null;
      this.endTimer = null;
      this.firstNotified = false;
      this.firstAt = 0;
      this._buf = new Float32Array(this.analyser.fftSize);
      this._level = 0;
      this.underruns = 0;
    }

    async _resume() {
      if (this.ctx.state === 'suspended') {
        try {
          await this.ctx.resume();
        } catch {}
      }
    }

    begin(gen, sampleRate) {
      this.cancel();
      this.activeGen = gen;
      this.sampleRate = sampleRate || 24000;
      this.nextTime = 0;
      this.scheduledThrough = 0;
      this.serverEndGen = null;
      this.firstNotified = false;
      this.underruns = 0;
      this._level = 0;
    }

    enqueue(gen, pcmBytes, sampleRate) {
      if (gen !== this.activeGen) return false;
      const view = new DataView(pcmBytes.buffer, pcmBytes.byteOffset, pcmBytes.byteLength);
      const count = Math.floor(pcmBytes.byteLength / 2);
      if (!count) return false;
      const samples = new Float32Array(count);
      for (let i = 0; i < count; i++) samples[i] = view.getInt16(i * 2, true) / 32768;
      this._resume();
      const now = this.ctx.currentTime;
      if (this.nextTime < now + 0.03) {
        if (this.scheduledThrough > 0) this.underruns++;
        this.nextTime = now + 0.075;
      }
      const buffer = this.ctx.createBuffer(1, count, this.sampleRate);
      buffer.getChannelData(0).set(samples);
      const source = this.ctx.createBufferSource();
      source.buffer = buffer;
      source.connect(this.master);
      source.start(this.nextTime);
      this.sources.add(source);
      source.onended = () => this.sources.delete(source);
      this.nextTime += buffer.duration;
      this.scheduledThrough = this.nextTime;
      if (!this.firstNotified) {
        this.firstNotified = true;
        this.firstAt = performance.now();
        this.onFirstScheduled(gen, this.firstAt);
      }
      return true;
    }

    markServerEnd(gen) {
      if (gen !== this.activeGen) return;
      this.serverEndGen = gen;
      this._scheduleEndCheck(gen);
    }

    _scheduleEndCheck(gen) {
      if (this.endTimer) clearTimeout(this.endTimer);
      const delay = Math.max(0, (this.scheduledThrough - this.ctx.currentTime) * 1000 + 90);
      this.endTimer = setTimeout(() => {
        this.endTimer = null;
        if (this.activeGen !== gen || this.serverEndGen !== gen) return;
        if (this.ctx.currentTime + 0.02 < this.scheduledThrough) {
          this._scheduleEndCheck(gen);
          return;
        }
        this.activeGen = null;
        this.serverEndGen = null;
        this.nextTime = 0;
        this.scheduledThrough = 0;
        this._level = 0;
        this.onPlaybackEnded(gen);
      }, delay);
    }

    cancel() {
      if (this.endTimer) {
        clearTimeout(this.endTimer);
        this.endTimer = null;
      }
      for (const source of this.sources) {
        try {
          source.onended = null;
          source.stop();
          source.disconnect();
        } catch {}
      }
      this.sources.clear();
      this.activeGen = null;
      this.serverEndGen = null;
      this.nextTime = 0;
      this.scheduledThrough = 0;
      this._level = 0;
    }

    getLevel() {
      if (this.activeGen === null && this.sources.size === 0) return 0;
      this.analyser.getFloatTimeDomainData(this._buf);
      let sum = 0;
      for (let i = 0; i < this._buf.length; i++) sum += this._buf[i] * this._buf[i];
      const rms = Math.sqrt(sum / this._buf.length);
      const target = Math.min(1, Math.pow(rms, 0.72) * 2.9);
      this._level = target > this._level ? this._level + (target - this._level) * 0.55 : this._level + (target - this._level) * 0.18;
      return this._level;
    }

    async suspend() {
      try {
        await this.ctx.suspend();
      } catch {}
    }
  }

  window.MoxAudio = { Capture, Player };
})();


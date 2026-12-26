// MOX — an original, procedurally drawn broadcast head.
// Everything here is vector canvas art and animation; no image assets.
(function () {
  'use strict';

  const TAU = Math.PI * 2;
  const clamp = (v, lo = 0, hi = 1) => Math.max(lo, Math.min(hi, v));
  const lerp = (a, b, t) => a + (b - a) * t;
  const ease = (cur, target, dt, speed) => cur + (target - cur) * (1 - Math.exp(-speed * dt));
  const rand = (a, b) => a + Math.random() * (b - a);

  function roundRectPath(ctx, x, y, w, h, r) {
    const rr = Math.min(r, w / 2, h / 2);
    ctx.beginPath();
    ctx.moveTo(x + rr, y);
    ctx.lineTo(x + w - rr, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + rr);
    ctx.lineTo(x + w, y + h - rr);
    ctx.quadraticCurveTo(x + w, y + h, x + w - rr, y + h);
    ctx.lineTo(x + rr, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - rr);
    ctx.lineTo(x, y + rr);
    ctx.quadraticCurveTo(x, y, x + rr, y);
    ctx.closePath();
  }

  class MoxAvatar {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.dpr = 1;
      this.w = 0;
      this.h = 0;
      this.time = 0;
      this.state = 'idle';
      this.stateTime = 0;
      this.pointerTarget = { x: 0, y: 0 };
      this.pointer = { x: 0, y: 0 };
      this.gaze = { x: 0, y: 0 };
      this.targetMouth = 0;
      this.mouth = 0;
      this.energy = 0;
      this.targetEnergy = 0;
      this.mic = 0;
      this.targetMic = 0;
      this.blinkAt = 2600;
      this.blinkStart = -1;
      this.nextGlitchAt = 4600;
      this.glitch = 0;
      this.glitchSeed = 1;
      this.off = document.createElement('canvas');
      this.offCtx = this.off.getContext('2d');
      this.expr = {
        browL: -0.03,
        browR: -0.03,
        browTilt: 0,
        smile: 0.08,
        eye: 0.06,
        asym: 0,
        tilt: 0.02,
        headX: 0,
        headY: 0,
      };
      this.target = { ...this.expr };
      this.last = 0;
      this._frame = this._frame.bind(this);
      this._resize = this._resize.bind(this);
      this._resize();
      if (window.ResizeObserver) {
        this.ro = new ResizeObserver(this._resize);
        this.ro.observe(canvas);
      } else {
        window.addEventListener('resize', this._resize);
      }
      requestAnimationFrame(this._frame);
    }

    _resize() {
      const rect = this.canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      this.dpr = Math.min(window.devicePixelRatio || 1, 2);
      this.w = rect.width;
      this.h = rect.height;
      const pw = Math.round(rect.width * this.dpr);
      const ph = Math.round(rect.height * this.dpr);
      if (this.canvas.width !== pw || this.canvas.height !== ph) {
        this.canvas.width = pw;
        this.canvas.height = ph;
        this.off.width = pw;
        this.off.height = ph;
      }
    }

    setState(state) {
      const next = ['listening', 'thinking', 'speaking', 'idle', 'offline'].includes(state) ? state : 'idle';
      if (next === this.state) return;
      this.state = next;
      this.stateTime = 0;
      if (next === 'thinking') this.pulseGlitch(0.6);
      else if (next === 'listening') this.pulseGlitch(0.28);
      else if (next === 'speaking') this.pulseGlitch(0.18);
      else if (next === 'idle') this.pulseGlitch(0.12);
      if (next === 'listening' || next === 'speaking') this.blinkAt = this.time + rand(1.5, 3.2);
    }

    setPointer(nx, ny) {
      this.pointerTarget.x = clamp(nx, -1, 1);
      this.pointerTarget.y = clamp(ny, -1, 1);
    }

    setMouth(level) {
      this.targetMouth = clamp(level, 0, 1);
    }

    setMicLevel(level) {
      this.targetMic = clamp(level, 0, 1);
    }

    setSpeechEnergy(level) {
      this.targetEnergy = clamp(level, 0, 1);
    }

    react(kind) {
      if (kind === 'error') this.pulseGlitch(0.95);
      else if (kind === 'interrupt') this.pulseGlitch(0.7);
      else if (kind === 'heard') this.pulseGlitch(0.32);
      else this.pulseGlitch(0.25);
    }

    pulseGlitch(amount) {
      this.glitch = Math.max(this.glitch, clamp(amount, 0, 1));
      this.glitchSeed = Math.floor(rand(1, 100000));
      this.nextGlitchAt = this.time + rand(3.5, 8.5);
    }

    _update(dt) {
      this.stateTime += dt;
      this.pointer.x = ease(this.pointer.x, this.pointerTarget.x, dt, 5);
      this.pointer.y = ease(this.pointer.y, this.pointerTarget.y, dt, 5);
      this.mic = ease(this.mic, this.targetMic, dt, 14);
      this.energy = ease(this.energy, this.targetEnergy, dt, 9);
      this.glitch = Math.max(0, this.glitch - dt * (1.16 + this.glitch * 1.8));
      if (this.time > this.nextGlitchAt && this.glitch < 0.04) {
        const engaged = this.state === 'listening' || this.state === 'thinking' || this.state === 'speaking';
        this.pulseGlitch(engaged ? rand(0.08, 0.25) : rand(0.04, 0.14));
      }

      // Blink. Sleepy states have their own heavy-lidded look.
      if (this.state === 'idle' || this.state === 'offline') {
        this.blinkStart = -1;
        this.target.eye = 0.055 + Math.sin(this.time * 0.7) * 0.012;
      } else {
        if (this.blinkStart < 0 && this.time >= this.blinkAt) {
          this.blinkStart = this.time;
          this.blinkAt = this.time + rand(2.3, 5.6);
        }
      }
      let blinkMul = 1;
      if (this.blinkStart >= 0) {
        const p = (this.time - this.blinkStart) / 0.155;
        if (p >= 1) {
          this.blinkStart = -1;
        } else {
          blinkMul = 1 - Math.sin(Math.PI * clamp(p, 0, 1)) * 0.97;
        }
      }
      this.blinkMul = blinkMul;

      const px = this.pointer.x;
      const py = this.pointer.y;
      let bx = 0;
      let by = 0;
      const t = this.target;
      if (this.state === 'listening') {
        t.browL = 0.27 + this.mic * 0.16;
        t.browR = 0.27 + this.mic * 0.16;
        t.browTilt = -0.02;
        t.smile = 0.35;
        t.asym = 0.1;
        t.eye = 1.03 + this.mic * 0.05;
        t.tilt = px * 0.062 + Math.sin(this.time * 0.8) * 0.009;
        t.headX = px * 4.5;
        t.headY = Math.sin(this.time * 4.1) * this.mic * 2.5;
        bx = px * 0.46;
        by = py * 0.28 + 0.04;
      } else if (this.state === 'thinking') {
        t.browL = 0.47;
        t.browR = 0.08;
        t.browTilt = -0.22;
        t.smile = 0.015;
        t.asym = 0.78;
        t.eye = 0.77;
        t.tilt = -0.06 + px * 0.016 + Math.sin(this.time * 0.9) * 0.012;
        t.headX = -3.5;
        t.headY = -1.5;
        bx = -0.55 + Math.sin(this.time * 0.9) * 0.12;
        by = -0.62 + Math.cos(this.time * 0.7) * 0.08;
      } else if (this.state === 'speaking') {
        const e = this.energy;
        t.browL = 0.16 + e * 0.48 + Math.sin(this.time * 3.2) * 0.07;
        t.browR = 0.18 + e * 0.44 + Math.sin(this.time * 2.7 + 1.2) * 0.07;
        t.browTilt = -0.06;
        t.smile = 0.29 + e * 0.14;
        t.asym = 0.06;
        t.eye = 0.97 + e * 0.07;
        t.tilt = px * 0.04 + Math.sin(this.time * 1.75) * 0.012;
        t.headX = px * 3;
        t.headY = Math.sin(this.time * 5.2) * e * 3.2;
        bx = px * 0.26;
        by = py * 0.1 + Math.sin(this.time * 2.2) * 0.035;
      } else {
        t.browL = -0.04;
        t.browR = -0.04;
        t.browTilt = 0;
        t.smile = 0.07;
        t.asym = 0.04;
        t.tilt = 0.025 + Math.sin(this.time * 0.55) * 0.012;
        t.headX = 0;
        t.headY = 2.2 + Math.sin(this.time * 0.7) * 1.4;
        bx = 0;
        by = 0.22;
      }
      this.expr.browL = ease(this.expr.browL, t.browL, dt, 10);
      this.expr.browR = ease(this.expr.browR, t.browR, dt, 10);
      this.expr.browTilt = ease(this.expr.browTilt, t.browTilt, dt, 10);
      this.expr.smile = ease(this.expr.smile, t.smile, dt, 8);
      this.expr.asym = ease(this.expr.asym, t.asym, dt, 8);
      this.expr.eye = ease(this.expr.eye, t.eye, dt, 12);
      this.expr.tilt = ease(this.expr.tilt, t.tilt, dt, 5);
      this.expr.headX = ease(this.expr.headX, t.headX, dt, 6);
      this.expr.headY = ease(this.expr.headY, t.headY, dt, 8);
      this.gaze.x = ease(this.gaze.x, bx, dt, 11);
      this.gaze.y = ease(this.gaze.y, by, dt, 11);

      let mouthTarget = 0;
      if (this.state === 'speaking') {
        const wobble = 0.94 + Math.sin(this.time * 17.3) * 0.035 + Math.sin(this.time * 9.1) * 0.045;
        mouthTarget = clamp(this.targetMouth * wobble, 0, 1);
        // Tiny lip flutter when the voice is quiet keeps the face from freezing mid-word.
        if (mouthTarget < 0.035 && this.targetEnergy > 0.04) mouthTarget = 0.09;
      }
      this.mouth = ease(this.mouth, mouthTarget, dt, mouthTarget > this.mouth ? 23 : 12);
    }

    _frame(now) {
      const dt = Math.min(0.05, this.last ? (now - this.last) / 1000 : 0.016);
      this.last = now;
      this.time += dt;
      this._update(dt);
      if (this.w && this.h) this._draw();
      requestAnimationFrame(this._frame);
    }

    _draw() {
      const ctx = this.ctx;
      const W = this.w;
      const H = this.h;
      const dpr = this.dpr;
      const scale = Math.min(W / 430, H / 520) * 1.0;
      const cx = W / 2;
      const cy = H * 0.47;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, W, H);
      this._drawBackdrop(ctx, W, H, cx, cy, scale);

      const bob = Math.sin(this.time * 1.55) * 1.8 + (this.state === 'idle' ? 1.4 : 0);
      ctx.save();
      ctx.translate(cx, cy + bob);
      ctx.scale(scale, scale);
      this._drawTorso(ctx);
      ctx.save();
      ctx.translate(0, 158);
      ctx.rotate(this.expr.tilt);
      ctx.translate(this.expr.headX, -158 + this.expr.headY);
      this._drawHead(ctx);
      ctx.restore();
      ctx.restore();

      this._drawStageLight(ctx, W, H);
      if (this.glitch > 0.035) this._drawGlitch(ctx);
    }

    // ---------------------------------------------------------------- backdrop
    _drawBackdrop(ctx, W, H, cx, cy, scale) {
      const engaged = this.state !== 'idle' && this.state !== 'offline';
      const pulse = 0.5 + 0.5 * Math.sin(this.time * 1.8);
      const bg = ctx.createLinearGradient(0, 0, 0, H);
      bg.addColorStop(0, '#071523');
      bg.addColorStop(0.46, '#08121b');
      bg.addColorStop(1, '#03080c');
      ctx.fillStyle = bg;
      ctx.fillRect(0, 0, W, H);

      // Retro broadcast sun behind the head: segmented bands in the palette.
      const R = Math.min(W * 0.39, H * 0.42);
      const discX = cx;
      const discY = cy - 4;
      ctx.save();
      ctx.beginPath();
      ctx.arc(discX, discY, R, 0, TAU);
      ctx.clip();
      const bands = ['#ff5f78', '#ff9864', '#ffc86b', '#77ecd5', '#59bfc5', '#6483d9', '#7256a8'];
      for (let i = 0; i < 24; i++) {
        const y0 = discY - R + (i / 24) * R * 2;
        ctx.globalAlpha = (engaged ? 0.25 : 0.12) + 0.035 * Math.sin(i * 1.7 + this.time * 0.25);
        ctx.fillStyle = bands[Math.floor((i / 24) * bands.length * 0.999)];
        ctx.fillRect(discX - R, y0, R * 2, R * 2 / 24 + 0.5);
      }
      ctx.globalAlpha = 1;
      const shade = ctx.createRadialGradient(discX, discY, R * 0.22, discX, discY, R);
      shade.addColorStop(0, 'rgba(5,10,15,0.02)');
      shade.addColorStop(0.63, 'rgba(5,10,15,0.28)');
      shade.addColorStop(1, 'rgba(3,7,11,0.95)');
      ctx.fillStyle = shade;
      ctx.fillRect(discX - R, discY - R, R * 2, R * 2);
      ctx.restore();

      // Thin orbital rings around the portrait.
      ctx.save();
      ctx.translate(discX, discY);
      ctx.lineWidth = 1;
      for (let i = 0; i < 3; i++) {
        const rr = R + 15 + i * 16;
        ctx.strokeStyle = `rgba(120, 244, 223, ${0.10 - i * 0.025 + (engaged ? 0.07 : 0)})`;
        ctx.beginPath();
        ctx.arc(0, 0, rr, 0, TAU);
        ctx.stroke();
      }
      const orbit = this.time * 0.22;
      for (let i = 0; i < 3; i++) {
        const rr = R + 23 + i * 16;
        const a = orbit + i * 2.17;
        ctx.strokeStyle = i === 1 ? 'rgba(255, 198, 107, 0.68)' : 'rgba(125, 245, 223, 0.62)';
        ctx.lineWidth = 2.2;
        ctx.beginPath();
        ctx.arc(0, 0, rr, a, a + 0.22 + i * 0.04);
        ctx.stroke();
      }
      ctx.restore();

      // Synth grid floor.
      const horizon = H * 0.73;
      ctx.save();
      ctx.lineWidth = 1;
      for (let i = 0; i <= 11; i++) {
        const x = -W * 1.2 + (i / 11) * W * 3.4;
        ctx.strokeStyle = `rgba(105, 232, 213, ${0.035 + (engaged ? 0.025 : 0)})`;
        ctx.beginPath();
        ctx.moveTo(cx, horizon);
        ctx.lineTo(x, H + 8);
        ctx.stroke();
      }
      for (let i = 0; i <= 9; i++) {
        const t = i / 9;
        const y = horizon + (H - horizon) * Math.pow(t, 1.7);
        ctx.strokeStyle = `rgba(105, 232, 213, ${0.045 + t * 0.07})`;
        ctx.beginPath();
        ctx.moveTo(0, y);
        ctx.lineTo(W, y);
        ctx.stroke();
      }
      const floorShade = ctx.createLinearGradient(0, horizon - 20, 0, H);
      floorShade.addColorStop(0, 'rgba(3,8,12,0)');
      floorShade.addColorStop(0.3, 'rgba(3,8,12,0.5)');
      floorShade.addColorStop(1, 'rgba(3,8,12,0.18)');
      ctx.fillStyle = floorShade;
      ctx.fillRect(0, horizon - 20, W, H - horizon + 20);
      ctx.restore();

      // Slow drifting signal motes.
      ctx.save();
      for (let i = 0; i < 22; i++) {
        const seed = i * 97.31;
        const speed = 1.2 + (i % 4) * 0.55;
        const x = (seed * 1.7 + this.time * speed * (i % 3 === 0 ? -1 : 1)) % (W + 20);
        const y = 30 + ((seed * 0.63 + Math.sin(this.time * 0.4 + i) * 8) % (horizon - 42) + (horizon - 42)) % (horizon - 42);
        const alpha = 0.06 + 0.16 * (0.5 + 0.5 * Math.sin(this.time * 0.9 + i * 2.2));
        ctx.fillStyle = i % 5 === 0 ? `rgba(255, 151, 128, ${alpha})` : `rgba(135, 242, 225, ${alpha * 0.7})`;
        ctx.fillRect(x - 10, y, 1 + (i % 3) * 0.6, 1 + (i % 3) * 0.6);
      }
      ctx.restore();

      // A warm horizon flare.
      const flare = ctx.createRadialGradient(cx, horizon, 0, cx, horizon, W * 0.58);
      flare.addColorStop(0, `rgba(255, 123, 110, ${engaged ? 0.11 : 0.045})`);
      flare.addColorStop(0.45, 'rgba(255, 123, 110, 0.025)');
      flare.addColorStop(1, 'rgba(255, 123, 110, 0)');
      ctx.fillStyle = flare;
      ctx.fillRect(0, horizon - 170, W, 260);
    }

    _drawStageLight(ctx, W, H) {
      // Edge shading keeps the HUD zones dark without flattening the character.
      const top = ctx.createLinearGradient(0, 0, 0, 86);
      top.addColorStop(0, 'rgba(2,6,10,0.92)');
      top.addColorStop(1, 'rgba(2,6,10,0)');
      ctx.fillStyle = top;
      ctx.fillRect(0, 0, W, 92);
      const bottom = ctx.createLinearGradient(0, H - 190, 0, H);
      bottom.addColorStop(0, 'rgba(2,6,10,0)');
      bottom.addColorStop(0.64, 'rgba(2,6,10,0.34)');
      bottom.addColorStop(1, 'rgba(2,6,10,0.92)');
      ctx.fillStyle = bottom;
      ctx.fillRect(0, H - 190, W, 190);
      const side = ctx.createLinearGradient(0, 0, 72, 0);
      side.addColorStop(0, 'rgba(2,6,10,0.42)');
      side.addColorStop(1, 'rgba(2,6,10,0)');
      ctx.fillStyle = side;
      ctx.fillRect(0, 0, 72, H);
    }

    _drawGlitch(ctx) {
      const canvas = this.canvas;
      const pw = canvas.width;
      const ph = canvas.height;
      const dpr = this.dpr;
      this.offCtx.setTransform(1, 0, 0, 1, 0, 0);
      this.offCtx.clearRect(0, 0, pw, ph);
      this.offCtx.drawImage(canvas, 0, 0);
      const energy = this.glitch;
      let seed = this.glitchSeed + Math.floor(this.time * 23);
      const rnd = () => {
        seed = (seed * 1664525 + 1013904223) >>> 0;
        return seed / 4294967296;
      };
      ctx.save();
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      const strips = 2 + Math.floor(energy * 5);
      for (let i = 0; i < strips; i++) {
        const sy = Math.floor(rnd() * (ph - 18));
        const sh = Math.max(2 * dpr, Math.floor(rnd() * (10 + energy * 22) * dpr));
        const dx = Math.round((rnd() - 0.5) * (16 + energy * 54) * dpr);
        ctx.drawImage(this.offCtx.canvas, 0, sy, pw, sh, dx, sy, pw, sh);
        if (rnd() < 0.34) {
          ctx.fillStyle = i % 2 ? 'rgba(255, 100, 125, 0.23)' : 'rgba(125, 245, 223, 0.2)';
          ctx.fillRect(dx + (rnd() - 0.5) * 30 * dpr, sy + sh * 0.2, (0.15 + rnd() * 0.35) * pw, Math.max(1 * dpr, sh * 0.25));
        }
      }
      if (energy > 0.35) {
        ctx.fillStyle = 'rgba(243, 237, 222, 0.32)';
        ctx.fillRect(0, Math.floor(rnd() * ph), pw, Math.max(1, dpr));
      }
      ctx.restore();
    }

    // ------------------------------------------------------------------ torso
    _drawTorso(ctx) {
      // Jacket silhouette.
      const jacket = ctx.createLinearGradient(-170, 230, 170, 420);
      jacket.addColorStop(0, '#122d3b');
      jacket.addColorStop(0.46, '#0b1b26');
      jacket.addColorStop(1, '#050d14');
      ctx.fillStyle = jacket;
      ctx.beginPath();
      ctx.moveTo(-208, 430);
      ctx.lineTo(-198, 314);
      ctx.bezierCurveTo(-158, 257, -99, 231, -62, 213);
      ctx.lineTo(62, 213);
      ctx.bezierCurveTo(99, 231, 158, 257, 198, 314);
      ctx.lineTo(208, 430);
      ctx.closePath();
      ctx.fill();
      ctx.strokeStyle = 'rgba(119, 234, 220, 0.28)';
      ctx.lineWidth = 2;
      ctx.stroke();

      // Neck.
      const neck = ctx.createLinearGradient(-45, 160, 45, 236);
      neck.addColorStop(0, '#d48d7e');
      neck.addColorStop(0.42, '#b96f74');
      neck.addColorStop(1, '#5f3c58');
      ctx.fillStyle = neck;
      ctx.beginPath();
      ctx.moveTo(-44, 137);
      ctx.bezierCurveTo(-47, 175, -53, 203, -65, 228);
      ctx.lineTo(65, 228);
      ctx.bezierCurveTo(53, 203, 47, 175, 44, 137);
      ctx.closePath();
      ctx.fill();
      ctx.fillStyle = 'rgba(35, 20, 41, 0.42)';
      ctx.beginPath();
      ctx.ellipse(0, 151, 51, 20, 0, 0, TAU);
      ctx.fill();

      // High-collared dark blouse with a teal throat clasp.
      ctx.fillStyle = '#0a1d28';
      ctx.beginPath();
      ctx.moveTo(-68, 219);
      ctx.lineTo(0, 252);
      ctx.lineTo(68, 219);
      ctx.lineTo(47, 318);
      ctx.lineTo(0, 359);
      ctx.lineTo(-47, 318);
      ctx.closePath();
      ctx.fill();
      ctx.strokeStyle = 'rgba(125, 245, 223, 0.32)';
      ctx.lineWidth = 2;
      ctx.stroke();

      // Lapels with neon piping.
      for (const s of [-1, 1]) {
        ctx.save();
        ctx.scale(s, 1);
        const lap = ctx.createLinearGradient(25, 230, 150, 335);
        lap.addColorStop(0, '#1a3f4c');
        lap.addColorStop(1, '#07151f');
        ctx.fillStyle = lap;
        ctx.beginPath();
        ctx.moveTo(68, 218);
        ctx.lineTo(36, 240);
        ctx.lineTo(48, 307);
        ctx.lineTo(113, 272);
        ctx.lineTo(166, 288);
        ctx.closePath();
        ctx.fill();
        ctx.strokeStyle = 'rgba(130, 245, 226, 0.65)';
        ctx.lineWidth = 2.2;
        ctx.beginPath();
        ctx.moveTo(67, 219);
        ctx.lineTo(36, 240);
        ctx.lineTo(48, 307);
        ctx.stroke();
        ctx.strokeStyle = 'rgba(255, 101, 122, 0.45)';
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        ctx.moveTo(57, 234);
        ctx.lineTo(94, 283);
        ctx.stroke();
        ctx.restore();
      }

      // Small gold clasp.
      ctx.fillStyle = '#ffc66b';
      ctx.beginPath();
      ctx.moveTo(0, 249);
      ctx.lineTo(9, 260);
      ctx.lineTo(0, 272);
      ctx.lineTo(-9, 260);
      ctx.closePath();
      ctx.fill();
      ctx.fillStyle = 'rgba(38, 20, 40, 0.52)';
      ctx.beginPath();
      ctx.arc(0, 260, 2.6, 0, TAU);
      ctx.fill();
    }

    // ------------------------------------------------------------------- head
    _facePath(ctx) {
      ctx.beginPath();
      ctx.moveTo(0, -160);
      ctx.bezierCurveTo(-42, -160, -96, -141, -119, -98);
      ctx.bezierCurveTo(-134, -70, -139, -31, -135, 7);
      ctx.bezierCurveTo(-132, 44, -119, 78, -99, 107);
      ctx.bezierCurveTo(-81, 133, -46, 163, -17, 170);
      ctx.bezierCurveTo(-8, 172, 8, 172, 17, 170);
      ctx.bezierCurveTo(46, 163, 81, 133, 99, 107);
      ctx.bezierCurveTo(119, 78, 132, 44, 135, 7);
      ctx.bezierCurveTo(139, -31, 134, -70, 119, -98);
      ctx.bezierCurveTo(96, -141, 42, -160, 0, -160);
      ctx.closePath();
    }

    _drawHead(ctx) {
      // Hair silhouette behind the face.
      const hair = ctx.createLinearGradient(-140, -230, 135, 30);
      hair.addColorStop(0, '#122a36');
      hair.addColorStop(0.34, '#091822');
      hair.addColorStop(0.72, '#14202f');
      hair.addColorStop(1, '#301828');
      ctx.fillStyle = hair;
      ctx.beginPath();
      ctx.moveTo(-132, -62);
      ctx.bezierCurveTo(-159, -116, -148, -178, -100, -212);
      ctx.bezierCurveTo(-68, -235, -23, -233, 2, -235);
      ctx.bezierCurveTo(55, -238, 106, -213, 131, -173);
      ctx.bezierCurveTo(149, -144, 149, -103, 135, -70);
      ctx.bezierCurveTo(133, -98, 117, -119, 96, -132);
      ctx.bezierCurveTo(48, -159, -43, -162, -92, -136);
      ctx.bezierCurveTo(-111, -124, -124, -96, -132, -62);
      ctx.closePath();
      ctx.fill();
      ctx.strokeStyle = 'rgba(117, 232, 220, 0.34)';
      ctx.lineWidth = 2;
      ctx.stroke();

      // Ear cuffs / headset pucks.
      for (const s of [-1, 1]) {
        ctx.save();
        ctx.scale(s, 1);
        ctx.fillStyle = '#0a1b25';
        ctx.strokeStyle = 'rgba(255, 198, 107, 0.72)';
        ctx.lineWidth = 2.2;
        ctx.beginPath();
        ctx.ellipse(139, 10, 14, 32, -0.08, 0, TAU);
        ctx.fill();
        ctx.stroke();
        ctx.strokeStyle = 'rgba(125, 245, 223, 0.62)';
        ctx.lineWidth = 1.6;
        ctx.beginPath();
        ctx.arc(143, 4, 8, -1.1, 1.25);
        ctx.stroke();
        ctx.fillStyle = '#ff6f83';
        ctx.beginPath();
        ctx.arc(145, 16, 2.2, 0, TAU);
        ctx.fill();
        ctx.restore();
      }

      // Face.
      ctx.save();
      this._facePath(ctx);
      const skin = ctx.createLinearGradient(-134, -138, 126, 172);
      skin.addColorStop(0, '#ffe0b6');
      skin.addColorStop(0.38, '#f2bc9c');
      skin.addColorStop(0.72, '#d38882');
      skin.addColorStop(1, '#a36276');
      ctx.fillStyle = skin;
      ctx.fill();
      ctx.clip();

      // Angular light planes (the low-poly ghost of 1980s CGI).
      const plane = (points, fill) => {
        ctx.beginPath();
        ctx.moveTo(points[0][0], points[0][1]);
        for (let i = 1; i < points.length; i++) ctx.lineTo(points[i][0], points[i][1]);
        ctx.closePath();
        ctx.fillStyle = fill;
        ctx.fill();
      };
      plane([[-130, -102], [-70, -132], [-36, -72], [-98, -34]], 'rgba(255, 241, 209, 0.19)');
      plane([[-130, -24], [-90, 12], [-104, 78], [-131, 49]], 'rgba(255, 238, 205, 0.14)');
      plane([[128, -98], [72, -124], [46, -68], [104, -28]], 'rgba(85, 55, 107, 0.24)');
      plane([[131, 6], [95, 45], [101, 104], [120, 88], [126, 42]], 'rgba(61, 38, 85, 0.23)');
      plane([[-80, 126], [-38, 152], [0, 170], [38, 152], [76, 127], [40, 142], [0, 156], [-40, 142]], 'rgba(58, 28, 67, 0.2)');
      plane([[-52, -150], [0, -162], [54, -149], [30, -126], [-30, -126]], 'rgba(255, 244, 216, 0.22)');
      // Soft cheek light.
      const cheek = ctx.createRadialGradient(-78, 52, 4, -78, 52, 66);
      cheek.addColorStop(0, 'rgba(255, 117, 116, 0.24)');
      cheek.addColorStop(1, 'rgba(255, 117, 116, 0)');
      ctx.fillStyle = cheek;
      ctx.fillRect(-140, -8, 130, 134);
      const cheek2 = ctx.createRadialGradient(82, 56, 4, 82, 56, 62);
      cheek2.addColorStop(0, 'rgba(255, 108, 127, 0.17)');
      cheek2.addColorStop(1, 'rgba(255, 108, 127, 0)');
      ctx.fillStyle = cheek2;
      ctx.fillRect(6, -6, 130, 132);
      // Subtle holo seam lines.
      ctx.save();
      ctx.strokeStyle = 'rgba(255, 241, 213, 0.11)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(-130, -24);
      ctx.lineTo(-92, 12);
      ctx.lineTo(-101, 61);
      ctx.moveTo(131, 5);
      ctx.lineTo(95, 45);
      ctx.lineTo(103, 85);
      ctx.stroke();
      ctx.restore();
      ctx.restore();

      // Face rim light.
      ctx.save();
      this._facePath(ctx);
      const edge = ctx.createLinearGradient(-135, 0, 136, 0);
      edge.addColorStop(0, 'rgba(255, 235, 206, 0.65)');
      edge.addColorStop(0.5, 'rgba(44, 25, 44, 0.35)');
      edge.addColorStop(1, 'rgba(123, 238, 224, 0.65)');
      ctx.strokeStyle = edge;
      ctx.lineWidth = 2.4;
      ctx.stroke();
      ctx.restore();

      // Hair fringe + glossy plane.
      const fringe = ctx.createLinearGradient(-110, -180, 118, -92);
      fringe.addColorStop(0, '#172f3c');
      fringe.addColorStop(0.42, '#09151f');
      fringe.addColorStop(0.7, '#1a2230');
      fringe.addColorStop(1, '#3a1c2d');
      ctx.fillStyle = fringe;
      ctx.beginPath();
      ctx.moveTo(-112, -114);
      ctx.bezierCurveTo(-92, -152, -50, -173, -17, -176);
      ctx.bezierCurveTo(25, -180, 67, -167, 94, -143);
      ctx.bezierCurveTo(111, -128, 122, -111, 127, -94);
      ctx.bezierCurveTo(89, -117, 48, -123, 9, -113);
      ctx.bezierCurveTo(-28, -104, -73, -102, -112, -114);
      ctx.closePath();
      ctx.fill();
      ctx.strokeStyle = 'rgba(119, 238, 223, 0.32)';
      ctx.lineWidth = 1.8;
      ctx.stroke();
      ctx.fillStyle = 'rgba(116, 235, 220, 0.2)';
      ctx.beginPath();
      ctx.moveTo(-104, -119);
      ctx.bezierCurveTo(-81, -144, -45, -159, -7, -161);
      ctx.bezierCurveTo(29, -162, 64, -151, 91, -130);
      ctx.bezierCurveTo(60, -142, 31, -146, 2, -141);
      ctx.bezierCurveTo(-35, -136, -73, -126, -104, -119);
      ctx.closePath();
      ctx.fill();
      ctx.fillStyle = 'rgba(255, 133, 124, 0.26)';
      ctx.beginPath();
      ctx.moveTo(117, -107);
      ctx.bezierCurveTo(109, -128, 89, -150, 63, -163);
      ctx.bezierCurveTo(91, -150, 115, -132, 127, -94);
      ctx.closePath();
      ctx.fill();
      // Sideburn wisps.
      ctx.fillStyle = '#0b1a24';
      ctx.beginPath();
      ctx.moveTo(-132, -86);
      ctx.bezierCurveTo(-144, -53, -143, -15, -135, 18);
      ctx.bezierCurveTo(-131, -17, -127, -52, -118, -80);
      ctx.closePath();
      ctx.fill();
      ctx.beginPath();
      ctx.moveTo(133, -84);
      ctx.bezierCurveTo(143, -51, 142, -18, 135, 10);
      ctx.bezierCurveTo(132, -20, 126, -50, 119, -76);
      ctx.closePath();
      ctx.fill();

      this._drawFeatures(ctx);
    }

    _drawFeatures(ctx) {
      // Brows first (behind the brow ridge shadow).
      this._drawBrow(ctx, -1);
      this._drawBrow(ctx, 1);
      // Eye sockets: soft, no filters.
      for (const s of [-1, 1]) {
        const g = ctx.createRadialGradient(s * 59, -37, 3, s * 59, -35, 50);
        g.addColorStop(0, 'rgba(82, 38, 64, 0.24)');
        g.addColorStop(1, 'rgba(82, 38, 64, 0)');
        ctx.fillStyle = g;
        ctx.fillRect(s * 59 - 51, -86, 102, 92);
      }
      this._drawEye(ctx, -1);
      this._drawEye(ctx, 1);
      this._drawNose(ctx);
      this._drawMouth(ctx);
    }

    _drawBrow(ctx, side) {
      const raise = side < 0 ? this.expr.browL : this.expr.browR;
      const tilt = this.expr.browTilt;
      const outerX = side * 104;
      const midX = side * 64;
      const innerX = side * 25;
      const lift = raise * 10;
      const outerY = -75 - lift - (side < 0 ? 0.8 : 0);
      const midY = -85 - lift - Math.max(0, raise) * 1.8;
      const innerY = -78 - lift + tilt * 12;
      ctx.save();
      const brow = ctx.createLinearGradient(outerX, outerY, innerX, innerY);
      brow.addColorStop(0, '#172331');
      brow.addColorStop(0.55, '#17202a');
      brow.addColorStop(1, '#2d1c2d');
      ctx.fillStyle = brow;
      ctx.beginPath();
      ctx.moveTo(outerX, outerY - 3);
      ctx.quadraticCurveTo(midX, midY - 7, innerX, innerY - 3.6);
      ctx.quadraticCurveTo(innerX + side * -1.5, innerY + 1.2, innerX, innerY + 3.2);
      ctx.quadraticCurveTo(midX, midY + 4.8, outerX, outerY + 3.3);
      ctx.closePath();
      ctx.fill();
      ctx.strokeStyle = 'rgba(132, 237, 223, 0.18)';
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.moveTo(outerX - side * 4, outerY - 1.3);
      ctx.quadraticCurveTo(midX, midY - 4.3, innerX + side * 3, innerY - 1.7);
      ctx.stroke();
      ctx.restore();
    }

    _eyeCanonicalPath(ctx) {
      ctx.beginPath();
      ctx.moveTo(-34, 0);
      ctx.bezierCurveTo(-29, -10, -20, -16, -9, -18);
      ctx.bezierCurveTo(4, -20, 20, -14, 32, -3);
      ctx.bezierCurveTo(23, 9, 8, 14, -8, 12);
      ctx.bezierCurveTo(-21, 11, -30, 6, -34, 0);
      ctx.closePath();
    }

    _drawEye(ctx, side) {
      const open = Math.max(0, this.expr.eye * (this.blinkMul ?? 1));
      const cx = side * 59;
      const cy = -33;
      ctx.save();
      ctx.translate(cx, cy);
      ctx.scale(side, 1); // canonical outer corner is at negative x

      if (open < 0.16) {
        // Closed lid: a soft curved lash line with tiny corner ticks.
        ctx.strokeStyle = '#301b2e';
        ctx.lineWidth = 3.6;
        ctx.lineCap = 'round';
        ctx.beginPath();
        ctx.moveTo(-33, -1);
        ctx.bezierCurveTo(-18, 9, 8, 11, 31, -2);
        ctx.stroke();
        ctx.strokeStyle = 'rgba(53, 25, 45, 0.46)';
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        ctx.moveTo(-31, -7);
        ctx.bezierCurveTo(-14, -2, 8, -2, 26, -7);
        ctx.stroke();
        ctx.strokeStyle = '#301b2e';
        ctx.lineWidth = 2.2;
        ctx.beginPath();
        ctx.moveTo(-31, -2);
        ctx.lineTo(-40, -7);
        ctx.moveTo(-26, 2);
        ctx.lineTo(-36, 1);
        ctx.stroke();
        ctx.restore();
        return;
      }

      const eyeScale = Math.min(open, 1.13);
      ctx.save();
      ctx.scale(1, eyeScale);
      ctx.save();
      this._eyeCanonicalPath(ctx);
      ctx.clip();

      // Sclera - warm ivory, never pure white.
      const white = ctx.createLinearGradient(0, -22, 0, 18);
      white.addColorStop(0, '#f5e8d7');
      white.addColorStop(0.55, '#fff4de');
      white.addColorStop(1, '#edcfc2');
      ctx.fillStyle = white;
      ctx.fillRect(-44, -28, 90, 54);

      // Iris follows the pointer (canonical X flips for the right eye).
      const gx = -side * this.gaze.x * 10.5; // after ctx.scale(side), this makes world gaze follow pointer
      const gy = this.gaze.y * 5.6;
      const iris = ctx.createRadialGradient(gx - 3, gy - 4, 2, gx, gy, 16.5);
      iris.addColorStop(0, '#f6d477');
      iris.addColorStop(0.3, '#8ce8c5');
      iris.addColorStop(0.67, '#3ab5ac');
      iris.addColorStop(1, '#0a4352');
      ctx.fillStyle = iris;
      ctx.beginPath();
      ctx.arc(gx, gy, 16, 0, TAU);
      ctx.fill();
      ctx.strokeStyle = '#062b37';
      ctx.lineWidth = 2.2;
      ctx.stroke();
      // Iris fibers.
      ctx.strokeStyle = 'rgba(210, 255, 230, 0.34)';
      ctx.lineWidth = 1;
      for (let i = 0; i < 10; i++) {
        const a = (i / 10) * TAU + 0.2;
        ctx.beginPath();
        ctx.moveTo(gx + Math.cos(a) * 8.5, gy + Math.sin(a) * 8.5);
        ctx.lineTo(gx + Math.cos(a) * 13.4, gy + Math.sin(a) * 13.4);
        ctx.stroke();
      }
      // Pupil.
      ctx.fillStyle = '#071017';
      ctx.beginPath();
      ctx.arc(gx, gy, 6.4, 0, TAU);
      ctx.fill();
      // Catchlights.
      ctx.fillStyle = 'rgba(255, 252, 236, 0.96)';
      ctx.beginPath();
      ctx.arc(gx - 5.2, gy - 5.5, 4.2, 0, TAU);
      ctx.fill();
      ctx.fillStyle = 'rgba(255, 252, 236, 0.64)';
      ctx.beginPath();
      ctx.arc(gx + 5.1, gy + 4.2, 1.8, 0, TAU);
      ctx.fill();
      // Upper-lid shadow inside the eye.
      const lidShade = ctx.createLinearGradient(0, -24, 0, -2);
      lidShade.addColorStop(0, 'rgba(35, 18, 40, 0.42)');
      lidShade.addColorStop(1, 'rgba(35, 18, 40, 0)');
      ctx.fillStyle = lidShade;
      ctx.fillRect(-40, -26, 82, 28);
      ctx.restore(); // clip

      // Upper lash line.
      ctx.strokeStyle = '#2b1a2c';
      ctx.lineWidth = 4.2;
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';
      ctx.beginPath();
      ctx.moveTo(-35, 0);
      ctx.bezierCurveTo(-27, -13, -9, -20, 7, -19);
      ctx.bezierCurveTo(17, -18, 26, -12, 32, -3);
      ctx.stroke();
      // Lower lid, much lighter.
      ctx.strokeStyle = 'rgba(60, 29, 48, 0.6)';
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      ctx.moveTo(-31, 4);
      ctx.bezierCurveTo(-13, 15, 13, 13, 30, -1);
      ctx.stroke();
      // Outer lashes.
      ctx.strokeStyle = '#2b1a2c';
      ctx.lineWidth = 2.3;
      ctx.beginPath();
      ctx.moveTo(-33, -1);
      ctx.lineTo(-41, -7);
      ctx.moveTo(-29, -6);
      ctx.lineTo(-36, -13);
      ctx.stroke();
      ctx.restore(); // eye scale

      // Under-eye warmth.
      ctx.strokeStyle = 'rgba(119, 52, 78, 0.24)';
      ctx.lineWidth = 1.6;
      ctx.beginPath();
      ctx.moveTo(-29, 18);
      ctx.quadraticCurveTo(2, 25, 29, 12);
      ctx.stroke();
      ctx.restore(); // mirror + translate
    }

    _drawNose(ctx) {
      // Soft side plane.
      const shade = ctx.createLinearGradient(0, -14, 20, 55);
      shade.addColorStop(0, 'rgba(91, 42, 70, 0.02)');
      shade.addColorStop(1, 'rgba(91, 42, 70, 0.3)');
      ctx.fillStyle = shade;
      ctx.beginPath();
      ctx.moveTo(8, -9);
      ctx.bezierCurveTo(15, 10, 20, 32, 23, 45);
      ctx.bezierCurveTo(17, 56, 7, 58, 0, 55);
      ctx.bezierCurveTo(11, 46, 10, 28, 4, 9);
      ctx.closePath();
      ctx.fill();
      // Bridge highlight.
      ctx.fillStyle = 'rgba(255, 240, 211, 0.27)';
      ctx.beginPath();
      ctx.moveTo(-7, -15);
      ctx.bezierCurveTo(-9, 2, -9, 22, -7, 40);
      ctx.bezierCurveTo(-2, 47, 0, 38, -1, 26);
      ctx.bezierCurveTo(-1, 8, -1, -7, 1, -16);
      ctx.closePath();
      ctx.fill();
      // Tip.
      ctx.fillStyle = 'rgba(255, 228, 198, 0.25)';
      ctx.beginPath();
      ctx.ellipse(-2, 45, 10, 7.4, -0.15, 0, TAU);
      ctx.fill();
      // Nostrils.
      ctx.fillStyle = 'rgba(61, 27, 51, 0.64)';
      ctx.beginPath();
      ctx.ellipse(-15, 53, 6, 2.8, 0.28, 0, TAU);
      ctx.ellipse(15, 53, 6, 2.8, -0.28, 0, TAU);
      ctx.fill();
      ctx.strokeStyle = 'rgba(71, 32, 58, 0.7)';
      ctx.lineWidth = 2;
      ctx.lineCap = 'round';
      ctx.beginPath();
      ctx.moveTo(-24, 46);
      ctx.quadraticCurveTo(-23, 54, -15, 56);
      ctx.moveTo(24, 46);
      ctx.quadraticCurveTo(23, 54, 15, 56);
      ctx.stroke();
      // A constellation of freckles across the bridge.
      ctx.fillStyle = 'rgba(102, 53, 65, 0.36)';
      for (const [x, y, r] of [[-21, 30, 1.4], [-30, 34, 1.2], [-15, 35, 1.0], [22, 28, 1.4], [31, 34, 1.2], [17, 36, 1.0], [6, 26, 1.0], [-6, 22, 1.1]]) {
        ctx.beginPath();
        ctx.arc(x, y, r, 0, TAU);
        ctx.fill();
      }
    }

    _drawMouth(ctx) {
      const open = clamp(this.mouth, 0, 1);
      const smile = this.expr.smile;
      const asym = this.expr.asym;
      const baseY = 101;
      const w = 52 + smile * 13 - open * 5.5;
      const lift = smile * 8.5;
      const cl = -lift - asym * 4;
      const cr = -lift + asym * 4;
      const openPx = open * 37;
      ctx.save();
      ctx.translate(0, baseY);
      ctx.lineJoin = 'round';
      ctx.lineCap = 'round';

      const lowerLip = ctx.createLinearGradient(0, 0, 0, 38);
      lowerLip.addColorStop(0, '#df7883');
      lowerLip.addColorStop(0.46, '#c85472');
      lowerLip.addColorStop(1, '#963b5c');
      const upperLip = ctx.createLinearGradient(0, -20, 0, 4);
      upperLip.addColorStop(0, '#c65973');
      upperLip.addColorStop(1, '#9e3b5e');

      if (openPx < 4.4) {
        // Closed lips: two sculpted halves meeting at a soft dark seam.
        ctx.fillStyle = lowerLip;
        ctx.beginPath();
        ctx.moveTo(-w, cl);
        ctx.bezierCurveTo(-w * 0.55, 5.5, w * 0.55, 5.5, w, cr);
        ctx.bezierCurveTo(w * 0.56, 18 + smile * 2, -w * 0.56, 18 + smile * 2, -w, cl);
        ctx.closePath();
        ctx.fill();
        ctx.fillStyle = upperLip;
        ctx.beginPath();
        ctx.moveTo(-w, cl);
        ctx.bezierCurveTo(-w * 0.62, -5, -w * 0.32, -10, -w * 0.12, -7);
        ctx.quadraticCurveTo(-w * 0.045, -10.5, 0, -5.5);
        ctx.quadraticCurveTo(w * 0.045, -10.5, w * 0.12, -7);
        ctx.bezierCurveTo(w * 0.32, -10, w * 0.62, -5, w, cr);
        ctx.bezierCurveTo(w * 0.5, 1.8, -w * 0.5, 1.8, -w, cl);
        ctx.closePath();
        ctx.fill();
        // Seam.
        ctx.strokeStyle = 'rgba(64, 23, 45, 0.8)';
        ctx.lineWidth = 2.3;
        ctx.beginPath();
        ctx.moveTo(-w + 2, cl + 0.5);
        ctx.bezierCurveTo(-w * 0.45, 0.3 + (cl + cr) * 0.22, w * 0.45, 0.3 + (cl + cr) * 0.22, w - 2, cr + 0.5);
        ctx.stroke();
        // Lower lip shine.
        ctx.fillStyle = 'rgba(255, 221, 211, 0.27)';
        ctx.beginPath();
        ctx.ellipse(-5, 11.5 + smile * 1.5, w * 0.25, 2.8, 0.02, 0, TAU);
        ctx.fill();
      } else {
        // Open mouth: lips surround a dark cavity with teeth and tongue.
        ctx.fillStyle = lowerLip;
        ctx.beginPath();
        ctx.moveTo(-w, cl);
        ctx.bezierCurveTo(-w * 0.62, -5, -w * 0.28, -11, 0, -8);
        ctx.bezierCurveTo(w * 0.28, -11, w * 0.62, -5, w, cr);
        ctx.bezierCurveTo(w * 0.58, openPx + 17.5, -w * 0.58, openPx + 17.5, -w, cl);
        ctx.closePath();
        ctx.fill();
        ctx.fillStyle = upperLip;
        ctx.beginPath();
        ctx.moveTo(-w, cl);
        ctx.bezierCurveTo(-w * 0.62, -5, -w * 0.32, -10, -w * 0.12, -7);
        ctx.quadraticCurveTo(-w * 0.045, -10.5, 0, -5.5);
        ctx.quadraticCurveTo(w * 0.045, -10.5, w * 0.12, -7);
        ctx.bezierCurveTo(w * 0.32, -10, w * 0.62, -5, w, cr);
        ctx.bezierCurveTo(w * 0.5, 0.8, -w * 0.5, 0.8, -w, cl);
        ctx.closePath();
        ctx.fill();

        const topEdge = 0.2 + openPx * 0.08;
        const il = -w + 5.5;
        const ir = w - 5.5;
        ctx.save();
        ctx.beginPath();
        ctx.moveTo(il, cl + 3.2);
        ctx.bezierCurveTo(il * 0.55, topEdge, ir * 0.55, topEdge, ir, cr + 3.2);
        ctx.bezierCurveTo(ir * 0.45, openPx + 1, il * 0.45, openPx + 1, il, cl + 3.2);
        ctx.closePath();
        ctx.fillStyle = '#2a0b1d';
        ctx.fill();
        ctx.clip();
        // Tongue.
        if (openPx > 11) {
          const tongue = ctx.createRadialGradient(0, openPx + 0.5, 1, 0, openPx + 0.5, w * 0.52);
          tongue.addColorStop(0, '#e57c8a');
          tongue.addColorStop(1, '#b54c68');
          ctx.fillStyle = tongue;
          ctx.beginPath();
          ctx.ellipse(0, openPx + 1.5, w * 0.44, Math.max(4, openPx * 0.3), 0, 0, TAU);
          ctx.fill();
        }
        // Upper teeth: a bright, thin curved plate just below the upper lip.
        if (openPx > 7.5) {
          const teeth = ctx.createLinearGradient(0, topEdge, 0, topEdge + Math.min(10, openPx * 0.42));
          teeth.addColorStop(0, '#fff9e9');
          teeth.addColorStop(1, '#e9dcc8');
          ctx.fillStyle = teeth;
          const th = Math.min(9.5, openPx * 0.36 + 2.2);
          ctx.beginPath();
          ctx.moveTo(il + 1.5, topEdge - 0.5);
          ctx.bezierCurveTo(il * 0.5, topEdge + 2.4, ir * 0.5, topEdge + 2.4, ir - 1.5, topEdge - 0.5);
          ctx.lineTo(ir - 4.5, topEdge + th);
          ctx.bezierCurveTo(ir * 0.45, topEdge + th + 1, il * 0.45, topEdge + th + 1, il + 4.5, topEdge + th);
          ctx.closePath();
          ctx.fill();
          ctx.strokeStyle = 'rgba(128, 94, 93, 0.33)';
          ctx.lineWidth = 1;
          for (const x of [-w * 0.24, 0, w * 0.24]) {
            ctx.beginPath();
            ctx.moveTo(x, topEdge + 1);
            ctx.lineTo(x, topEdge + th - 1.2);
            ctx.stroke();
          }
        }
        ctx.restore();

        // Lip edge line around the opening.
        ctx.strokeStyle = 'rgba(71, 25, 50, 0.7)';
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(il, cl + 3.2);
        ctx.bezierCurveTo(il * 0.55, topEdge, ir * 0.55, topEdge, ir, cr + 3.2);
        ctx.bezierCurveTo(ir * 0.45, openPx + 1, il * 0.45, openPx + 1, il, cl + 3.2);
        ctx.stroke();
        // Lower lip highlight.
        ctx.fillStyle = 'rgba(255, 221, 211, 0.25)';
        ctx.beginPath();
        ctx.ellipse(-3, openPx + 10.5, w * 0.27, 3.2, 0.02, 0, TAU);
        ctx.fill();
      }

      // Dimples at the corners.
      ctx.fillStyle = 'rgba(74, 31, 52, 0.44)';
      ctx.beginPath();
      ctx.ellipse(-w - 2, cl + 2, 3.2, 1.7, 0.55, 0, TAU);
      ctx.ellipse(w + 2, cr + 2, 3.2, 1.7, -0.55, 0, TAU);
      ctx.fill();

      // Soft shadow under the lower lip.
      ctx.fillStyle = 'rgba(78, 33, 57, 0.18)';
      ctx.beginPath();
      ctx.ellipse(0, openPx + 21, w * 0.46, 4, 0, 0, TAU);
      ctx.fill();
      ctx.restore();
    }
  }

  window.MoxAvatar = MoxAvatar;
})();


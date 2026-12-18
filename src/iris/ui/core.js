/* Original Animated IRIS Optical Core (lightweight Canvas 2D, no avatar, no lip sync) */
(function () {
  const STATE_COLORS = {
    idle:       { primary: "#00E5FF", secondary: "#2979FF", glow: "rgba(0,229,255,0.22)", speed: 0.45 },
    listening:  { primary: "#00F5FF", secondary: "#00B0FF", glow: "rgba(0,245,255,0.36)", speed: 1.05 },
    processing: { primary: "#40C4FF", secondary: "#536DFE", glow: "rgba(64,196,255,0.34)", speed: 2.35 },
    speaking:   { primary: "#00E5FF", secondary: "#64FFDA", glow: "rgba(100,255,218,0.34)", speed: 1.5 },
    executing:  { primary: "#FFB300", secondary: "#00E5FF", glow: "rgba(255,179,0,0.32)", speed: 1.9 },
    success:    { primary: "#00E676", secondary: "#00E5FF", glow: "rgba(0,230,118,0.34)", speed: 0.9 },
    error:      { primary: "#FF3D57", secondary: "#FF8A80", glow: "rgba(255,61,87,0.36)", speed: 1.2 },
  };

  class IrisCoreRenderer {
    constructor(canvas) {
      this.canvas = canvas;
      this.ctx = canvas.getContext("2d");
      this.state = "idle";
      this.level = 0;
      this.targetLevel = 0;
      this.phase = 0;
      this.reducedMotion = false;
    }

    setState(state) {
      this.state = STATE_COLORS[state] ? state : "idle";
    }

    setLevel(level) {
      this.targetLevel = Math.max(0, Math.min(1, Number(level) || 0));
    }

    draw(dt) {
      const ctx = this.ctx;
      const w = this.canvas.width;
      const h = this.canvas.height;
      const cx = w / 2;
      const cy = h / 2;
      const rBase = Math.min(w, h) * 0.34;
      const cfg = STATE_COLORS[this.state] || STATE_COLORS.idle;

      this.level += (this.targetLevel - this.level) * Math.min(1, dt * 10);
      const speed = this.reducedMotion ? 0.15 : cfg.speed;
      this.phase += dt * speed;

      ctx.clearRect(0, 0, w, h);

      // Ambient radial glow
      const pulse = 1 + 0.04 * Math.sin(this.phase * 2.4) + this.level * 0.16;
      const grad = ctx.createRadialGradient(cx, cy, rBase * 0.15, cx, cy, rBase * 1.48 * pulse);
      grad.addColorStop(0, cfg.glow);
      grad.addColorStop(1, "rgba(0,0,0,0)");
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(cx, cy, rBase * 1.48 * pulse, 0, Math.PI * 2);
      ctx.fill();

      // Subtle dashed outer radar ring
      ctx.save();
      ctx.translate(cx, cy);
      ctx.rotate(this.phase * 0.2);
      ctx.setLineDash([5, 9]);
      ctx.strokeStyle = "rgba(41,121,255,0.42)";
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.arc(0, 0, rBase * 1.24, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();

      // Reactive radial waveform ticks when listening / speaking / processing
      const bars = 48;
      const ampBase = this.state === "speaking" ? 0.26 : this.state === "listening" ? 0.12 + this.level * 0.72 : 0.04;
      ctx.save();
      ctx.translate(cx, cy);
      for (let i = 0; i < bars; i++) {
        const ang = (i / bars) * Math.PI * 2 + this.phase * 0.35;
        const wave = Math.abs(Math.sin(this.phase * 3.8 + i * 0.48)) * ampBase;
        const len = rBase * (0.04 + wave * 0.35);
        const r0 = rBase * 1.01;
        const r1 = r0 + len;
        ctx.strokeStyle = i % 2 === 0 ? cfg.primary : cfg.secondary;
        ctx.globalAlpha = 0.28 + Math.min(0.7, wave * 2.2);
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(Math.cos(ang) * r0, Math.sin(ang) * r0);
        ctx.lineTo(Math.cos(ang) * r1, Math.sin(ang) * r1);
        ctx.stroke();
      }
      ctx.restore();

      // Counter-rotating luminous arcs
      const arcs = [
        { r: rBase * 0.94, w: 4.2, span: 1.55, offset: 0, dir: 1, col: cfg.primary },
        { r: rBase * 0.94, w: 3.0, span: 1.15, offset: 3.0, dir: 1, col: cfg.secondary },
        { r: rBase * 0.76, w: 2.5, span: 2.1, offset: 1.2, dir: -1.35, col: cfg.secondary },
        { r: rBase * 0.62, w: 2.0, span: 1.3, offset: 0.4, dir: 1.8, col: cfg.primary },
      ];
      for (const a of arcs) {
        const start = this.phase * a.dir + a.offset;
        ctx.save();
        ctx.translate(cx, cy);
        ctx.strokeStyle = a.col;
        ctx.lineWidth = a.w;
        ctx.lineCap = "round";
        ctx.globalAlpha = 0.92;
        ctx.beginPath();
        ctx.arc(0, 0, a.r, start, start + a.span);
        ctx.stroke();
        ctx.restore();
      }

      // Geometric aperture chevrons
      ctx.save();
      ctx.translate(cx, cy);
      ctx.rotate(-this.phase * 0.28);
      ctx.strokeStyle = cfg.primary;
      ctx.globalAlpha = 0.5;
      ctx.lineWidth = 1.6;
      for (let k = 0; k < 6; k++) {
        const ang = (k * Math.PI) / 3;
        ctx.beginPath();
        ctx.moveTo(Math.cos(ang) * rBase * 0.7, Math.sin(ang) * rBase * 0.7);
        ctx.lineTo(Math.cos(ang + 0.36) * rBase * 0.52, Math.sin(ang + 0.36) * rBase * 0.52);
        ctx.lineTo(Math.cos(ang + 0.22) * rBase * 0.39, Math.sin(ang + 0.22) * rBase * 0.39);
        ctx.stroke();
      }
      ctx.restore();

      // Optical core sphere
      const coreR = rBase * (0.28 + this.level * 0.08 + 0.015 * Math.sin(this.phase * 3));
      ctx.fillStyle = "#061226";
      ctx.strokeStyle = cfg.primary;
      ctx.lineWidth = 2.6;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();

      ctx.fillStyle = cfg.primary;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR * 0.56, 0, Math.PI * 2);
      ctx.fill();

      ctx.fillStyle = "#ECFDFF";
      ctx.beginPath();
      ctx.arc(cx, cy, coreR * 0.24, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  const instances = [];
  let rafId = null;
  let lastTs = performance.now();

  function tick(ts) {
    const dt = Math.min(0.05, (ts - lastTs) / 1000);
    lastTs = ts;
    // Only draw visible canvases to save CPU/GPU on HP Victus 15
    if (!document.hidden) {
      for (const inst of instances) {
        if (inst.canvas.offsetParent !== null) {
          inst.draw(dt);
        }
      }
    }
    rafId = requestAnimationFrame(tick);
  }

  window.IRISCore = {
    register(canvasId) {
      const el = document.getElementById(canvasId);
      if (!el) return null;
      const inst = new IrisCoreRenderer(el);
      instances.push(inst);
      if (!rafId) rafId = requestAnimationFrame(tick);
      return inst;
    },
    setState(state) {
      for (const inst of instances) inst.setState(state);
    },
    setLevel(level) {
      for (const inst of instances) inst.setLevel(level);
    },
    setReducedMotion(flag) {
      for (const inst of instances) inst.reducedMotion = Boolean(flag);
    },
  };
})();

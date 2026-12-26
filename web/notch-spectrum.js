"use strict";

class SpectrumView {
  constructor(panel, targetFor, updateBand) {
    this.panel = panel;
    this.canvas = panel.querySelector("canvas");
    this.status = panel.querySelector(".spectrum-status");
    this.targetFor = targetFor;
    this.updateBand = updateBand;
    this.canvas.addEventListener("click", event => this.pick(event));
    panel.addEventListener("toggle", () => this.sync());
  }

  sync() {
    if (!this.panel.matches(":popover-open") || document.hidden) {
      this.stop();
      return;
    }
    const target = this.targetFor();
    if (!target.url) {
      this.stop();
      this.notice(target.message);
      this.draw();
      return;
    }
    if (this.view?.key === target.key) return;
    this.stop();
    const request = {...target, controller: new AbortController()};
    this.view = request;
    this.notice("Waiting for live spectrum…");
    this.draw();
    void this.poll(request);
  }

  stop() {
    if (this.view) {
      this.view.controller.abort();
      clearTimeout(this.view.timer);
      this.view = null;
    }
    this.frame = null;
  }

  notice(text) {
    if (this.status.textContent !== text) this.status.textContent = text;
  }

  async poll(request) {
    if (this.view !== request) return;
    let interval = 220;
    try {
      const signal = AbortSignal.any([request.controller.signal, AbortSignal.timeout(2500)]);
      const response = await fetch(request.url, {signal, cache: "no-store"});
      const frame = await response.json();
      if (this.view !== request) return;
      if (!response.ok) throw new Error(frame.error || "Spectrum unavailable.");
      if (frame.centerHz !== request.centerHz || frame.mode !== request.mode)
        throw new Error("Waiting for the selected tuning to reach the receiver.");
      this.frame = frame;
      this.updateBand(frame, request.key);
      this.showFrameStatus();
    } catch (error) {
      if (this.view !== request) return;
      this.frame = null;
      this.notice(error.message);
      interval = 900;
    }
    this.draw();
    request.timer = setTimeout(() => void this.poll(request), interval);
  }

  pick(event) {
    const target = this.targetFor();
    if (!this.frame || !this.geometry || target.key !== this.view?.key) return;
    const bounds = this.canvas.getBoundingClientRect();
    const x = event.clientX - bounds.left;
    const y = event.clientY - bounds.top;
    const {left, right, top, bottom, span} = this.geometry;
    if (x < left || x > right || y < top || y > bottom) return;
    const offset = Math.round((x - left) / (right - left) * 2 * span - span);
    this.selectOffset(offset);
    this.showFrameStatus();
    this.draw();
  }

  draw() {
    const {canvas, frame} = this;
    const width = canvas.clientWidth, height = canvas.clientHeight;
    if (width < 100 || height < 80) return;
    const scale = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(width * scale) || canvas.height !== Math.round(height * scale)) {
      canvas.width = Math.round(width * scale);
      canvas.height = Math.round(height * scale);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    ctx.clearRect(0, 0, width, height);
    const left = 36, right = width - 13, top = 9, bottom = height - 23;
    const span = frame ? frame.binHz * frame.powers.length / 2 : this.view?.mode === "nfm" ? 10000 : 5000;
    this.geometry = {left, right, top, bottom, span};
    const x = hz => left + (hz + span) / (2 * span) * (right - left);
    ctx.font = "10px monospace";
    ctx.lineWidth = 1;
    ctx.fillStyle = "#a4b8ae";
    ctx.strokeStyle = "#334743";
    for (const offset of [-span, -span / 2, 0, span / 2, span]) {
      ctx.beginPath();
      ctx.moveTo(x(offset), top);
      ctx.lineTo(x(offset), bottom);
      ctx.stroke();
      if (width < 260 && Math.abs(offset) === span / 2) continue;
      ctx.textAlign = offset === -span ? "left" : offset === span ? "right" : "center";
      const label = offset > 0 ? `+${offset / 1000}` : offset < 0 ? `−${-offset / 1000}` : "0";
      ctx.fillText(label, x(offset), height - 7);
    }
    if (!frame) return;

    const {powers, binHz, passband} = frame;
    const maxDb = Math.ceil(Math.max(...powers) / 10) * 10 + 5;
    const minDb = maxDb - 70;
    const y = db => bottom - Math.max(0, Math.min(1, (db - minDb) / (maxDb - minDb))) * (bottom - top);
    ctx.textAlign = "right";
    for (const db of [maxDb - 5, maxDb - 25, maxDb - 45, maxDb - 65]) {
      ctx.beginPath();
      ctx.moveTo(left, y(db));
      ctx.lineTo(right, y(db));
      ctx.stroke();
      ctx.fillText(String(Math.round(db)), left - 4, y(db) + 3);
    }
    if (passband) {
      const low = Math.max(-span, passband.lowHz);
      const high = Math.min(span, passband.highHz);
      if (high > low) {
        ctx.fillStyle = "#87b76135";
        ctx.fillRect(x(low), top, x(high) - x(low), bottom - top);
      }
    }
    ctx.strokeStyle = "#b8ed77";
    ctx.beginPath();
    for (let i = 0; i < powers.length; i++) {
      const offset = (i - powers.length / 2) * binHz;
      if (i === 0) ctx.moveTo(x(offset), y(powers[i]));
      else ctx.lineTo(x(offset), y(powers[i]));
    }
    ctx.stroke();
    this.drawOverlay(ctx, {x, top, bottom, span});
  }
}

class NotchSpectrum extends SpectrumView {
  constructor(panel, targetFor, readNotch, setNotch, updateBand) {
    super(panel, targetFor, updateBand);
    this.readNotch = readNotch;
    this.setNotch = setNotch;
  }

  showFrameStatus() {
    const {frame} = this;
    const notch = this.readNotch();
    const center = (frame.centerHz / 1000).toFixed(3);
    let message = "Click either side to place an RF notch.";
    if (notch.enabled && Number.isFinite(notch.rfHz)) {
      const rf = (notch.rfHz / 1000).toFixed(3);
      const audio = notchAudioFrequency(frame.passband, notch.rfHz - frame.centerHz, 1, Infinity);
      message = audio === null ? `Notch at ${rf} kHz is on standby.` : `Notch at ${rf} kHz is active (${audio} Hz audio).`;
    }
    this.notice(`${center} kHz · ${message}`);
  }

  selectOffset(offset) {
    this.setNotch(this.frame.centerHz + offset);
  }

  drawOverlay(ctx, {x, top, bottom, span}) {
    const {frame} = this;
    const {passband} = frame;
    const notch = this.readNotch();
    if (!notch.enabled) return;
    const locked = Number.isFinite(notch.rfHz);
    const offsets = locked ? [notch.rfHz - frame.centerHz] : passband
      ? [notch.center - passband.shiftHz, -notch.center - passband.shiftHz] : [];
    for (const offset of offsets) {
      if (Math.abs(offset) > span) continue;
      const active = notchAudioFrequency(passband, offset, 1, Infinity) !== null;
      if (!active && !locked) continue;
      ctx.fillStyle = active ? "#ffd38b50" : "#ffd38b22";
      const half = notch.width / 2;
      const low = Math.max(-span, offset - half);
      const high = Math.min(span, offset + half);
      ctx.fillRect(x(low), top, Math.max(1, x(high) - x(low)), bottom - top);
      ctx.strokeStyle = "#ffd38b";
      ctx.setLineDash(active ? [] : [4, 3]);
      ctx.beginPath();
      ctx.moveTo(x(offset), top);
      ctx.lineTo(x(offset), bottom);
      ctx.stroke();
      ctx.setLineDash([]);
    }
  }
}

class PassbandSpectrum extends SpectrumView {
  constructor(panel, targetFor, updateBand, hasOverride, setPassband) {
    super(panel, targetFor, updateBand);
    this.hasOverride = hasOverride;
    this.inputs = [...panel.querySelectorAll(".pb-edge")];
    this.apply = panel.querySelector(".pb-apply");
    this.restore = panel.querySelector(".pb-restore");
    this.feedback = panel.querySelector(".pb-feedback");
    this.edited = false;
    for (const input of this.inputs) {
      input.addEventListener("input", () => this.edit());
    }
    panel.querySelector("form").addEventListener("submit", event => {
      event.preventDefault();
      if (!this.apply.disabled) void setPassband(this.edges());
    });
    this.restore.addEventListener("click", () => void setPassband(null));
    panel.addEventListener("toggle", event => {
      if (event.newState === "closed") this.resetDraft();
    });
  }

  sync() {
    super.sync();
    this.updateControls();
  }

  resetDraft() {
    this.edited = false;
    this.feedback.hidden = true;
  }

  edges() {
    return this.inputs.map(input => input.valueAsNumber);
  }

  edit() {
    this.edited = true;
    this.feedback.hidden = true;
    this.showFrameStatus();
    this.draw();
  }

  selectOffset(offset) {
    const band = this.frame.passband;
    if (!band) return;
    const [low, high] = this.edges();
    const index = !Number.isFinite(low) || (Number.isFinite(high) && offset <= (low + high) / 2) ? 0 : 1;
    this.inputs[index].value = offset;
    this.edit();
  }

  showFrameStatus() {
    const band = this.frame?.passband;
    if (!band) {
      if (this.frame) this.notice("Waiting for the receiver to confirm the passband…");
      return;
    }
    const span = this.frame.binHz * this.frame.powers.length / 2;
    for (const input of this.inputs) {
      input.min = -span;
      input.max = span;
    }
    if (!this.edited) {
      this.inputs[0].value = Math.round(band.lowHz);
      this.inputs[1].value = Math.round(band.highHz);
    }
    const center = (this.frame.centerHz / 1000).toFixed(3);
    this.notice(`${center} kHz · Live edges ${band.lowHz} to ${band.highHz} Hz`);
  }

  updateControls() {
    const band = this.frame?.passband;
    const [low, high] = this.edges();
    const valid = this.inputs.every(input => input.validity.valid) && low < high;
    for (const input of this.inputs) input.disabled = !band;
    this.apply.disabled = !band || !this.edited || !valid || (low === band.lowHz && high === band.highHz);
    this.restore.disabled = !this.view || !this.hasOverride();
  }

  draw() {
    super.draw();
    this.updateControls();
  }

  drawOverlay(ctx, {x, top, bottom, span}) {
    if (!this.edited) return;
    const [low, high] = this.edges();
    if (!(low < high && low >= -span && high <= span)) return;
    ctx.fillStyle = "#84baff38";
    ctx.fillRect(x(low), top, x(high) - x(low), bottom - top);
    ctx.strokeStyle = "#84baff";
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    for (const edge of [low, high]) {
      ctx.moveTo(x(edge), top);
      ctx.lineTo(x(edge), bottom);
    }
    ctx.stroke();
    ctx.setLineDash([]);
  }
}

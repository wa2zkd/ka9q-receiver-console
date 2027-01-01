"use strict";

// SPDX-License-Identifier: GPL-3.0-only
// Adapted from the notch, squelch, and noise blanker in wa2n-code/ka9q-web.
// Each processor handles the mono channel before its stereo pan and volume.
const FM_MODES = new Set(["nfm", "wfm"]);
const VOICE_MODES = new Set(["usb", "lsb", "am", "sam"]);
const NOTCH_MODES = new Set(["usb", "lsb", "cwu", "cwl"]);
const clip = value => Math.max(0, Math.min(1, value));

class BiquadNotch {
  constructor(center, width, rate) {
    // Audio EQ Cookbook notch, matching ka9q-web's RF-notch audio stage.
    const alpha = Math.tan(Math.PI * width / rate);
    this.b0 = 1 / (1 + alpha);
    this.b1 = -2 * Math.cos(2 * Math.PI * center / rate) * this.b0;
    this.a2 = (1 - alpha) * this.b0;
    this.delay1 = 0;
    this.delay2 = 0;
  }

  sample(value) {
    const output = this.b0 * value + this.delay1;
    this.delay1 = this.b1 * (value - output) + this.delay2;
    this.delay2 = this.b0 * value - this.a2 * output;
    return output;
  }
}

class NotchStage {
  constructor(rate) {
    this.rate = rate;
    this.transitionSamples = Math.max(1, Math.round(0.012 * rate));
    this.center = null;
    this.width = 0;
    this.filter = this.previous = null;
    this.remaining = 0;
  }

  process(samples, center, width) {
    if (!this.remaining && (this.center !== center || (center !== null && this.width !== width))) {
      this.previous = this.filter;
      this.center = center;
      this.width = width;
      this.filter = center === null ? null : new BiquadNotch(center, width, this.rate);
      this.remaining = this.transitionSamples;
    }
    if (!this.filter && !this.remaining) return;

    for (let i = 0; i < samples.length; i++) {
      const value = samples[i];
      const wet = this.filter ? this.filter.sample(value) : value;
      if (this.remaining) {
        const mix = 1 - this.remaining / this.transitionSamples;
        const old = this.previous ? this.previous.sample(value) : value;
        samples[i] = old + mix * (wet - old);
        if (--this.remaining === 0) this.previous = null;
      } else samples[i] = wet;
    }
  }
}

// Sixth-order elliptic high-pass with a 300 Hz passband edge, 0.25 dB ripple,
// and at least 40 dB rejection across the CTCSS band. Normalized analog
// sections store the s² and constant numerator terms and the s and constant
// denominator terms (the s² denominator coefficient is 1). From
// scipy.signal.ellip(6, 0.25, 40, 1, "highpass", analog=True, output="sos").
const CTCSS_HIGH_PASS_SECTIONS = [
  [0.971627951577, 0.086393892528, 2.392289935506, 2.633354807278],
  [1, 0.495648749545, 0.457028216266, 1.213296491700],
  [1, 0.720804709065, 0.080984213174, 0.966047213258],
];

class CtcssHighPass {
  constructor(rate) {
    // Bilinear transform with prewarping at the passband edge.
    const warp = Math.tan(Math.PI * 300 / rate);
    const squared = warp * warp;
    this.sections = CTCSS_HIGH_PASS_SECTIONS.map(([numerator2, numerator0, denominator1, denominator0]) => {
      const damped = denominator1 * warp;
      const constant = denominator0 * squared;
      const scale = 1 / (1 + damped + constant);
      return {
        b0: (numerator2 + numerator0 * squared) * scale,
        b1: 2 * (numerator0 * squared - numerator2) * scale,
        a1: 2 * (constant - 1) * scale,
        a2: (1 - damped + constant) * scale,
        delay1: 0,
        delay2: 0,
      };
    });
    this.fadeLength = Math.max(1, Math.round(rate * 0.012));
    this.fade = 0;
  }

  process(samples, enabled) {
    const target = enabled ? this.fadeLength : 0;
    const step = enabled ? 1 : -1;
    for (let index = 0; index < samples.length; index++) {
      if (this.fade !== target) this.fade += step;
      if (!this.fade) break;
      const dry = samples[index];
      let wet = dry;
      for (const section of this.sections) {
        const output = section.b0 * wet + section.delay1;
        section.delay1 = section.b1 * wet - section.a1 * output + section.delay2;
        section.delay2 = section.b0 * wet - section.a2 * output;
        wet = output;
      }
      samples[index] = dry + this.fade / this.fadeLength * (wet - dry);
    }
    return this.fade > 0;
  }
}

class NoiseBlanker {
  constructor(rate) {
    this.maxWidth = Math.ceil(rate * 0.0025);
    this.lead = Math.ceil(rate * 0.00035);
    this.release = Math.ceil(rate * 0.00065);
    this.delay = this.maxWidth + this.lead + this.release + 1;
    this.ring = new Float32Array(this.delay + 1);
    this.warmup = Math.ceil(rate * 0.04);
    this.silenceLimit = Math.ceil(rate * 0.005);
    this.smoothing = 1 / (rate * 0.008);
    this.frame = this.baseline = this.envelope = this.previous = this.repaired = this.silent = 0;
    this.start = this.lastPeak = -1;
    this.ready = this.warmup;
  }

  sample(value, threshold) {
    const {ring, frame} = this;
    ring[frame % ring.length] = value;
    const level = Math.abs(value), slope = Math.abs(value - this.previous);
    const peak = Math.max(level, Math.abs(this.previous));
    this.previous = value;
    if (value === 0) this.silent++;
    else {
      if (this.silent >= this.silenceLimit) this.ready = frame + this.warmup;
      this.silent = 0;
    }
    const background = Math.max(0.00012, this.baseline);
    const signal = Math.max(0.00012, this.envelope);
    this.baseline += (Math.min(slope, 3 * background) - this.baseline) * this.smoothing;
    this.envelope += (Math.min(level, 3 * signal) - this.envelope) * this.smoothing;
    if (frame >= this.ready && slope > threshold * background && (this.start >= 0 || peak > 2.5 * signal)) {
      if (this.start < 0) this.start = frame;
      this.lastPeak = frame;
    } else if (this.start >= 0 && frame - this.lastPeak >= this.release) {
      if (this.lastPeak - this.start <= this.maxWidth) {
        const first = this.start - this.lead;
        const anchor = ring[first % ring.length];
        for (let i = first + 1; i < frame; i++)
          ring[i % ring.length] = anchor + (value - anchor) * (i - first) / (frame - first);
        this.repaired++;
      }
      this.start = -1;
    }
    this.frame++;
    return ring[(frame + ring.length - this.delay) % ring.length];
  }
}

class VoiceSquelch {
  constructor(rate) {
    this.rate = rate;
    this.hop = Math.round(rate * 0.01);
    this.audio = new Float32Array(Math.round(rate * 0.04));
    this.window = this.audio.map((_, index) => 0.5 - 0.5 * Math.cos(2 * Math.PI * index / this.audio.length));
    this.analysis = new Float32Array(this.audio.length);
    this.coeff = Array.from({length: 100}, (_, i) => 2 * Math.cos(2 * Math.PI * (300 + 25 * i) / rate));
    this.power = new Float64Array(100);
    this.delay = new Float32Array(Math.ceil(rate * 0.26));
    this.base = new Float64Array(6);
    this.history = [];
    this.change = [];
    this.offset = this.delayOffset = this.counter = this.frames = this.votes = this.hold = 0;
    this.gate = false;
    this.gain = 1;
    this.status = "Calibrating";
  }

  detect(prefs) {
    const {audio, power, analysis, history, base} = this;
    const mean = audio.reduce((sum, value) => sum + value, 0) / audio.length;
    let peak = 0, rms = 0;
    for (let i = 0; i < audio.length; i++) {
      const value = audio[(this.offset + i) % audio.length] - mean;
      analysis[i] = value * this.window[i];
      peak = Math.max(peak, value * value);
      rms += value * value / audio.length;
    }
    const bands = [0, 0, 0, 0, 0, 0], edges = [600, 1000, 1500, 2000, 2500, 2800];
    let band = 0, total = 1e-18, logs = 0, top = 0;
    for (let k = 0; k < power.length; k++) {
      if (300 + 25 * k >= edges[band]) band++;
      let a = 0, d = 0;
      const coefficient = this.coeff[k];
      for (const value of analysis) {
        const next = value + coefficient * a - d;
        d = a;
        a = next;
      }
      power[k] = Math.max(1e-18, a * a + d * d - coefficient * a * d);
      if (power[k] > power[top]) top = k;
      bands[band] += power[k];
      total += power[k];
      logs += Math.log(power[k]);
    }
    if (!this.gate && rms > 1e-13) {
      history.push(bands);
      if (history.length > 500) history.shift();
    }
    this.frames++;
    if (history.length < 100) {
      this.status = `Calibrating ${history.length}%`;
      return;
    }
    if (!base[0] || this.frames % 20 === 0) {
      for (let i = 0; i < base.length; i++) {
        const series = history.map(row => row[i]).sort((a, b) => a - b);
        base[i] = Math.max(1e-18, series[Math.floor(series.length * 0.4)]);
      }
    }
    const db = 10 * Math.log10(total / base.reduce((a, b) => a + b));
    const levels = bands.map((value, i) => 10 * Math.log10(Math.max(value, 1e-18) / base[i]));
    this.change.push(levels);
    if (this.change.length > 50) this.change.shift();
    let variation = 0;
    for (let i = 5; i < this.change.length; i++)
      for (let k = 0; k < 6; k++) variation += Math.abs(this.change[i][k] - this.change[i - 5][k]);
    const mod = clip((variation / Math.max(1, 6 * (this.change.length - 5)) - 1.7) / 3);
    const shape = clip((0.51 - Math.exp(logs / 100) * 100 / total) / 0.38);
    const occupancy = clip(levels.filter(value => value > 2.5).length / 3);
    const signal = clip(db / 8);
    const score = 100 * (prefs.detector === "SNR" ? signal :
      prefs.detector === "VOICE" ? 0.5 * shape + 0.3 * mod + 0.2 * occupancy :
      0.3 * signal + 0.2 * shape + 0.3 * mod + 0.2 * occupancy);
    const line = power.slice(Math.max(0, top - 2), top + 3).reduce((a, b) => a + b, 0) / total;
    const valid = rms > 1e-13 && !(prefs.rejectTone && line > 0.72) && !(prefs.rejectImpulse && peak > 60 * rms);
    this.votes = valid && score >= prefs.threshold ? Math.min(5, this.votes + 1) : Math.max(0, this.votes - 2);
    if (this.votes >= 5 || (this.gate && valid && score >= prefs.threshold - 15)) {
      this.gate = true;
      this.hold = prefs.hang;
    } else if ((this.hold -= 10) <= 0) this.gate = false;
    this.status = `${this.gate ? "Open" : "Muted"} · ${score.toFixed(0)}/100`;
  }

  sample(value, prefs, lag, floor) {
    this.audio[this.offset] = value;
    this.offset = (this.offset + 1) % this.audio.length;
    this.delay[this.delayOffset] = value;
    const read = (this.delayOffset + this.delay.length - lag) % this.delay.length;
    this.delayOffset = (this.delayOffset + 1) % this.delay.length;
    if (++this.counter >= this.hop) {
      this.counter = 0;
      this.detect(prefs);
    }
    this.gain = this.gate ? Math.min(1, this.gain + 200 / this.rate) :
      Math.max(floor, this.gain - 1 / (0.03 * this.rate));
    return this.delay[read] * Math.max(floor, this.gain);
  }
}

function notchAudioFrequency(band, offsetHz, minHz, maxHz) {
  if (!band || !Number.isFinite(offsetHz) || offsetHz < band.lowHz || offsetHz > band.highHz) return null;
  // radiod shifts the signal before folding both sides into real mono PCM.
  const center = Math.round(Math.abs(offsetHz + band.shiftHz));
  return center >= minHz && center <= maxHz && center < band.sampleRate / 2 ? center : null;
}

function channelNotchCenter(prefs, radio, band, rate) {
  if (!prefs.notch || !NOTCH_MODES.has(radio.mode)) return null;
  const center = Number.isFinite(prefs.notchRfHz)
    ? notchAudioFrequency(band, prefs.notchRfHz - radio.hz, 1, rate / 2)
    : prefs.notchFrequency;
  return center > 0 && center < rate / 2 ? center : null;
}

class ChannelDSP {
  constructor(rate) {
    this.rate = rate;
    this.notch = new NotchStage(rate);
    this.configure = "";
    this.fmGain = 1;
    this.fmOpen = false;
    this.fmBelow = 0;
    this.ctcssFilter = null;
    this.status = "SQ off";
    this.repaired = 0;
  }

  process(samples, prefs, radio, band = null, right = null) {
    const voice = VOICE_MODES.has(radio.mode);
    const notchCenter = channelNotchCenter(prefs, radio, band, this.rate);
    const notchWidth = Math.max(5, Math.min(500, prefs.notchWidth));
    this.notch.process(samples, notchCenter, notchWidth);
    const config = `${radio.hz}/${radio.mode}/${prefs.sq}/${prefs.detector}/${prefs.nb}`;
    if (config !== this.configure) {
      this.configure = config;
      this.nb = voice && prefs.nb ? new NoiseBlanker(this.rate) : null;
      this.voice = voice && prefs.sq ? new VoiceSquelch(this.rate) : null;
      this.fmOpen = false;
      this.fmBelow = 0;
      this.repaired = 0;
    }
    const lag = Math.round(prefs.delay * this.rate / 1000);
    const floor = 10 ** (-prefs.depth / 20);
    const threshold = 18 - 0.13 * prefs.sensitivity;
    for (let i = 0; i < samples.length; i++) {
      if (this.nb) samples[i] = this.nb.sample(samples[i], threshold);
      if (this.voice) samples[i] = this.voice.sample(samples[i], prefs, lag, floor);
    }
    this.repaired = this.nb?.repaired || 0;
    this.status = this.voice?.status || "SQ off";
    if (radio.mode === "nfm") {
      if (prefs.ctcssHighPass) this.ctcssFilter ??= new CtcssHighPass(this.rate);
      if (this.ctcssFilter && !this.ctcssFilter.process(samples, prefs.ctcssHighPass)) this.ctcssFilter = null;
    } else this.ctcssFilter = null;
    if (!FM_MODES.has(radio.mode)) return;

    const enabled = prefs.sq && !prefs.monitor;
    const fresh = Number.isFinite(radio.snr) && Date.now() / 1000 - radio.updated <= 6;
    if (!enabled || !fresh) {
      this.fmOpen = false;
      this.fmBelow = 0;
    } else {
      if (radio.snr >= prefs.fmThreshold) this.fmOpen = true;
      this.fmBelow = this.fmOpen && radio.snr < prefs.fmThreshold - 2 ?
        this.fmBelow + samples.length / this.rate : 0;
      if (this.fmBelow >= 0.18) this.fmOpen = false;
    }
    const open = !enabled || !fresh || this.fmOpen;
    const step = 1 / (this.rate * 0.008);
    for (let i = 0; i < samples.length; i++) {
      this.fmGain = open ? Math.min(1, this.fmGain + step) : Math.max(0, this.fmGain - step);
      samples[i] *= this.fmGain;
      if (right) right[i] *= this.fmGain;
    }
    this.status = !prefs.sq ? "SQ off" : prefs.monitor ? "Monitor" :
      !fresh ? "Waiting for SNR" : this.fmOpen ? "Open" : "Muted";
  }
}

if (typeof module === "object")
  module.exports = {BiquadNotch, NotchStage, NoiseBlanker, VoiceSquelch, ChannelDSP,
    notchAudioFrequency, channelNotchCenter};

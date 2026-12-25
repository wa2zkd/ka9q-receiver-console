"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {NotchStage, ChannelDSP} = require("../web/dsp.js");

const rate = 12000;

function tone(frequency, seconds = 1) {
  return Float32Array.from({length: rate * seconds}, (_, i) => Math.sin(2 * Math.PI * frequency * i / rate));
}

function rms(samples, skip = 0) {
  let power = 0;
  for (let i = skip; i < samples.length; i++) power += samples[i] ** 2;
  return Math.sqrt(power / (samples.length - skip));
}

function preferences(overrides = {}) {
  return {sq: false, nb: false, notch: false, notchFrequency: 1000, notchWidth: 30,
    detector: "HYBRID", threshold: 58, hang: 1200, depth: 80, delay: 150,
    rejectTone: true, rejectImpulse: true, sensitivity: 50, fmThreshold: 8, monitor: false,
    ...overrides};
}

test("notch attenuates its center without suppressing a distant tone", () => {
  const atCenter = tone(1000);
  const away = tone(2000);
  new NotchStage(rate).process(atCenter, 1000, 30);
  new NotchStage(rate).process(away, 1000, 30);
  const settled = rate / 4;
  assert.ok(rms(atCenter, settled) < 0.02, `center RMS was ${rms(atCenter, settled)}`);
  assert.ok(rms(away, settled) > 0.65, `passband RMS was ${rms(away, settled)}`);
});

test("each channel keeps independent notch state", () => {
  const filtered = tone(1000);
  const untouched = filtered.slice();
  const radio = {hz: 7100000, mode: "usb"};
  const first = new ChannelDSP(rate);
  const second = new ChannelDSP(rate);
  first.process(filtered, preferences({notch: true}), radio);
  second.process(untouched, preferences(), radio);
  const settled = rate / 4;
  assert.ok(rms(filtered, settled) < 0.02);
  assert.ok(rms(untouched, settled) > 0.7);
  assert.notEqual(first.notch, second.notch);
});

test("notch follows ka9q-web's USB, LSB, and CW mode support", () => {
  for (const mode of ["usb", "lsb", "cwu", "cwl"]) {
    const samples = tone(1000);
    new ChannelDSP(rate).process(samples, preferences({notch: true}), {hz: 7100000, mode});
    assert.ok(rms(samples, rate / 4) < 0.02, `${mode} did not notch`);
  }
  for (const mode of ["am", "sam", "nfm"]) {
    const samples = tone(1000);
    new ChannelDSP(rate).process(samples, preferences({notch: true}), {hz: 7100000, mode});
    assert.ok(rms(samples, rate / 4) > 0.7, `${mode} should bypass notch`);
  }
});

test("changing notch frequency crossfades without invalid samples", () => {
  const stage = new NotchStage(rate);
  const samples = tone(1000);
  stage.process(samples.subarray(0, rate / 2), 1000, 30);
  stage.process(samples.subarray(rate / 2), 1500, 80);
  assert.ok(samples.every(Number.isFinite));
  let largestStep = 0;
  for (let i = 1; i < samples.length; i++) largestStep = Math.max(largestStep, Math.abs(samples[i] - samples[i - 1]));
  assert.ok(largestStep < 0.6, `largest transition step was ${largestStep}`);
});

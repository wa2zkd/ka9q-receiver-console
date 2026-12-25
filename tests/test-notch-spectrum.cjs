"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {notchAudioFrequency, channelNotchCenter} = require("../web/dsp.js");

test("RF picks map to audio only on the receiver's selected sideband", () => {
  const usb = {lowHz: 50, highHz: 3000, shiftHz: 0, sampleRate: 12000};
  const lsb = {...usb, lowHz: -3000, highHz: -50};
  assert.equal(notchAudioFrequency(usb, 1200, 20, 5000), 1200);
  assert.equal(notchAudioFrequency(lsb, -1200, 20, 5000), 1200);
  assert.equal(notchAudioFrequency(usb, -1200, 20, 5000), null);
  assert.equal(notchAudioFrequency(usb, 4000, 20, 5000), null);
  assert.equal(notchAudioFrequency(null, 1200, 20, 5000), null);
});

test("CW picks account for the signed shift and reject invalid audio frequencies", () => {
  const cwu = {lowHz: -400, highHz: 400, shiftHz: 650, sampleRate: 12000};
  const cwl = {...cwu, shiftHz: -650};
  assert.equal(notchAudioFrequency(cwu, 100, 20, 5000), 750);
  assert.equal(notchAudioFrequency(cwl, 100, 20, 5000), 550);
  assert.equal(notchAudioFrequency({...cwu, shiftHz: -100}, 100, 20, 5000), null);
  assert.equal(notchAudioFrequency({...cwu, sampleRate: 1000}, 100, 20, 5000), null);
});

test("RF locks work on both sides and stay on standby outside the confirmed passband", () => {
  const radio = {mode: "usb", hz: 8912000};
  const wide = {lowHz: -5000, highHz: 5000, shiftHz: 0, sampleRate: 12000};
  const narrow = {...wide, lowHz: 50, highHz: 3000};
  for (const mode of ["usb", "lsb"]) {
    for (const offset of [-5000, -1400, 1400, 5000]) {
      const prefs = {notch: true, notchRfHz: radio.hz + offset};
      assert.equal(channelNotchCenter(prefs, {...radio, mode}, wide, 12000), Math.abs(offset));
    }
  }
  const locked = {notch: true, notchRfHz: radio.hz - 1400, notchFrequency: 800};
  assert.equal(channelNotchCenter(locked, radio, narrow, 12000), null);
  assert.equal(channelNotchCenter(locked, radio, null, 12000), null);
  assert.equal(channelNotchCenter(locked, {...radio, hz: radio.hz - 2000}, narrow, 12000), 600);
  assert.equal(channelNotchCenter(locked, {...radio, hz: radio.hz + 2000}, narrow, 12000), null);
  assert.equal(channelNotchCenter({...locked, notchRfHz: null}, radio, null, 12000), 800);
});

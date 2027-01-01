"use strict";

// Record the incoming 16-bit PCM before Web Audio processing, following ka9q-web v2.96.2.
class PcmRecording {
  constructor(hz, mode, channel, started = new Date()) {
    const utc = started.toISOString().replace(/:/g, "_").replace(/\.\d+Z$/, "Z");
    const safeMode = mode.replace(/[^a-z0-9_-]/gi, "") || "rx";
    this.filename = `${utc}_${(hz / 1000).toFixed(3)}kHz_${safeMode}_ch${channel}.wav`;
    this.rate = null;
    this.channels = null;
    this.size = 0;
    this.chunks = [];
    this.buffer = new Uint8Array(64 * 1024);
    this.used = 0;
  }

  append(rate, bytes, channels = 1) {
    if (!bytes.length) return true;
    // A single RIFF/WAV file has one PCM format and a 32-bit size field.
    if ((this.rate !== null && (rate !== this.rate || channels !== this.channels)) ||
        36 + this.size + bytes.length > 0xffffffff) return false;
    this.rate = rate;
    this.channels = channels;
    if (this.used + bytes.length > this.buffer.length) {
      this.chunks.push(this.buffer.subarray(0, this.used));
      this.buffer = new Uint8Array(Math.max(64 * 1024, bytes.length));
      this.used = 0;
    }
    this.buffer.set(bytes, this.used);
    this.used += bytes.length;
    this.size += bytes.length;
    return true;
  }

  wav() {
    if (!this.size) return null;
    const header = new Uint8Array(44);
    const view = new DataView(header.buffer);
    const text = new TextEncoder();
    header.set(text.encode("RIFF"), 0);
    view.setUint32(4, 36 + this.size, true);
    header.set(text.encode("WAVEfmt "), 8);
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, this.channels, true);
    view.setUint32(24, this.rate, true);
    view.setUint32(28, this.rate * this.channels * 2, true);
    view.setUint16(32, this.channels * 2, true);
    view.setUint16(34, 16, true);
    header.set(text.encode("data"), 36);
    view.setUint32(40, this.size, true);
    return new Blob([header, ...this.chunks, this.buffer.subarray(0, this.used)], {type: "audio/wav"});
  }
}

if (typeof module === "object") module.exports = PcmRecording;

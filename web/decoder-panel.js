"use strict";

const DECODER_NAMES = {cw: "CW", hfdl: "HFDL", freedv: "FreeDV"};
const CW_DECODE_MODES = new Set(["usb", "lsb", "cwu", "cwl"]);

class ChannelDecoderPanel {
  constructor(panel, channel, target, applyMix, api = "/api", audioHeaders = () => ({})) {
    this.channel = channel;
    this.target = target;
    this.applyMix = applyMix;
    this.api = api;
    this.audioHeaders = audioHeaders;
    const find = selector => panel.querySelector(selector);
    this.buttons = [...panel.querySelectorAll("[data-decoder]")];
    this.status = find(".decoder-status");
    this.cwOptions = find(".cw-options");
    this.pitch = find(".cw-pitch");
    this.autoPitch = find(".cw-auto");
    this.freedvOptions = find(".freedv-options");
    this.edges = [...panel.querySelectorAll(".freedv-edge")];
    this.signal = find(".freedv-signal");
    this.listen = find(".freedv-listen");
    this.transcriptPanel = find(".decoder-text");
    this.transcript = find("textarea");
    this.save = find(".decoder-save");
    this.copy = find(".decoder-copy");
    this.clear = find(".decoder-clear");
    this.messages = {cw: "", hfdl: ""};
    this.mode = null;
    this.sideband = "usb";
    this.filter = [800, 2200];
    this.key = "";
    for (const button of this.buttons) button.addEventListener("click", () => this.toggle(button.dataset.decoder));
    this.pitch.addEventListener("change", () => this.resetCw());
    this.autoPitch.addEventListener("change", () => this.resetCw());
    this.freedvOptions.addEventListener("submit", event => {
      event.preventDefault();
      const [low, high] = this.edges.map(edge => edge.valueAsNumber);
      if (!Number.isInteger(low) || !Number.isInteger(high) || low >= high ||
          this.edges.some(edge => !edge.validity.valid)) {
        this.status.textContent = "Enter two ordered whole-number edges in the FreeDV sideband.";
        return;
      }
      if (this.filter[0] !== low || this.filter[1] !== high) {
        this.filter = [low, high];
        this.sync();
      }
    });
    this.listen.addEventListener("click", () => void this.toggleAudio());
    this.clear.addEventListener("click", () => {
      this.messages[this.textMode] = "";
      this.updateTranscript();
    });
    this.copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(this.transcript.value);
      } catch {
        this.transcript.select();
        document.execCommand("copy");
      }
    });
    this.save.addEventListener("click", () => {
      const link = document.createElement("a");
      const url = URL.createObjectURL(new Blob([this.transcript.value], {type: "text/plain;charset=utf-8"}));
      const time = new Date().toISOString().slice(0, 19).replace(/:/g, "-");
      link.href = url;
      link.download = `ka9q-${this.textMode}-ch${this.channel}-${time}Z.txt`;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    });
  }

  toggle(mode) {
    if (mode === this.mode) {
      this.stop();
      return;
    }
    this.stop();
    this.mode = mode;
    this.textMode = mode === "freedv" ? null : mode;
    this.status.textContent = "";
    this.updateTranscript();
    this.sync();
  }

  resetInput() {
    this.request?.abort();
    this.request = null;
    this.key = "";
    this.signal.textContent = "";
    this.resetCw();
    this.stopAudio();
  }

  stop() {
    this.mode = null;
    this.resetInput();
    this.sync();
  }

  unavailable(mode, tuning) {
    if (tuning.demo || !tuning.ready) return "A live receiver connection is required.";
    if (mode !== "cw" && !tuning.available?.[mode]) return `${DECODER_NAMES[mode]} is unavailable on the receiver host.`;
    if (!tuning.active) return "Tune this channel first.";
    if (mode === "cw")
      return CW_DECODE_MODES.has(tuning.mode) ? "" : "CW decoding is available in USB, LSB, CW-U, and CW-L.";
    if (tuning.source.startsWith("extra:")) return "Native decoding needs a channel on this radiod receiver.";
    if (tuning.hz < (mode === "hfdl" ? 1000000 : 100000) || tuning.hz > 30000000)
      return mode === "hfdl" ? "Tune to a frequency from 1 to 30 MHz." : "Tune to a frequency from 100 kHz to 30 MHz.";
    return "";
  }

  sync() {
    const tuning = this.target();
    const tips = {cw: "Decode Morse tones from this channel’s audio in USB, LSB, CW-U, or CW-L.", hfdl: "Decode HFDL from a private I/Q stream.",
      freedv: "Decode FreeDV RADE V2 on this channel’s USB or LSB sideband. Other modes use USB."};
    for (const button of this.buttons) {
      const mode = button.dataset.decoder;
      const active = mode === this.mode;
      const message = this.unavailable(mode, tuning);
      button.disabled = !active && Boolean(message);
      button.title = active ? `Stop ${DECODER_NAMES[mode]} decoding on this channel.` : message || tips[mode];
      button.setAttribute("aria-pressed", String(active));
    }
    this.cwOptions.hidden = this.mode !== "cw";
    this.freedvOptions.hidden = this.mode !== "freedv";
    this.transcriptPanel.hidden = !this.textMode;
    if (!this.mode) {
      this.status.textContent = "";
      return;
    }
    const message = this.unavailable(this.mode, tuning);
    this.listen.disabled = this.mode !== "freedv" || Boolean(message) || (!this.request && !this.audio);
    if (message) {
      this.resetInput();
      this.status.textContent = message;
    } else if (this.mode === "cw") {
      if (!tuning.audio) this.resetCw();
      this.cwStatus(tuning);
    } else {
      if (this.mode === "freedv") this.syncSideband(tuning.mode === "lsb" ? "lsb" : "usb");
      const key = JSON.stringify([this.mode, tuning.source, tuning.hz, this.mode === "freedv" ? this.filter : null]);
      if (this.key === key) return;
      // Restart the private stream on retune. Retain the user's Listen selection.
      this.request?.abort();
      this.clearAudioQueue();
      this.signal.textContent = "";
      this.key = key;
      const controller = new AbortController();
      this.request = controller;
      this.listen.disabled = this.mode !== "freedv";
      void this.readNative(controller, this.mode, tuning.source);
    }
  }

  syncSideband(sideband) {
    if (sideband === this.sideband) return;
    this.sideband = sideband;
    this.filter = [-this.filter[1], -this.filter[0]];
    const [min, max] = sideband === "lsb" ? [-4000, 0] : [0, 4000];
    this.edges.forEach((edge, index) => {
      edge.min = min;
      edge.max = max;
      edge.inputMode = sideband === "lsb" ? "text" : "numeric";
      edge.value = this.filter[index];
    });
  }

  updateTranscript() {
    const value = this.messages[this.textMode] || "";
    this.transcript.value = value;
    this.transcript.scrollTop = this.transcript.scrollHeight;
    this.save.disabled = this.copy.disabled = this.clear.disabled = !value;
  }

  append(text, mode = this.mode) {
    const box = this.transcript;
    const {selectionStart, selectionEnd, scrollTop} = box;
    const atEnd = box.scrollHeight - scrollTop - box.clientHeight <= 5;
    const selecting = document.activeElement === box && selectionStart !== selectionEnd;
    const value = this.messages[mode] + text;
    const trimmed = Math.max(0, value.length - 120000);
    this.messages[mode] = value.slice(trimmed);
    this.updateTranscript();
    if (selecting) box.setSelectionRange(Math.max(0, selectionStart - trimmed), Math.max(0, selectionEnd - trimmed));
    if (!atEnd || selecting) box.scrollTop = scrollTop;
  }

  resetCw() {
    clearTimeout(this.cwTimer);
    this.cw = null;
    this.cwRate = null;
  }

  cwPitch(tuning) {
    const shift = tuning.mode === "cwu" || tuning.mode === "cwl" ? Math.abs(tuning.shift) : 0;
    const fallback = Math.max(Number(this.pitch.min), Math.min(Number(this.pitch.max), Math.round(shift || 500)));
    this.pitch.placeholder = String(fallback);
    return this.pitch.validity.valid && this.pitch.value ? this.pitch.valueAsNumber : fallback;
  }

  cwStatus(tuning) {
    const pitch = this.cwPitch(tuning);
    const text = !tuning.audio ? "Start audio to decode CW." : !this.autoPitch.checked ? `Fixed · ${pitch} Hz` :
      this.cw?.pitch ? `Locked · ${Math.round(this.cw.pitch / 5) * 5} Hz` : `Searching near ${pitch} Hz`;
    const speed = this.cw?.wpm ? ` · ~${this.cw.wpm} WPM` : "";
    if (this.status.textContent !== text + speed) this.status.textContent = text + speed;
  }

  feedCw(rate, samples) {
    if (this.mode !== "cw") return;
    const tuning = this.target();
    if (this.unavailable("cw", tuning) || !tuning.audio) return;
    const pitch = this.cwPitch(tuning);
    if (this.cwRate !== rate || this.cw?.nominalPitch !== pitch) {
      this.cw = new CWDecoder(rate, 1, pitch, this.autoPitch.checked, text => this.append(text, "cw"));
      this.cwRate = rate;
    }
    this.cw.feed(samples);
    clearTimeout(this.cwTimer);
    this.cwTimer = setTimeout(() => {
      this.cw?.silence(Math.ceil(rate * 1.3));
      this.cwStatus(this.target());
    }, 1200);
    this.cwStatus(tuning);
  }

  async readNative(controller, mode, source) {
    const sideband = this.sideband.toUpperCase();
    this.status.textContent = mode === "freedv" ? `Starting FreeDV ${sideband}…` : `Starting ${DECODER_NAMES[mode]}…`;
    let retuned = false;
    try {
      const query = new URLSearchParams({source});
      if (mode === "freedv") {
        query.set("low", this.filter[0]);
        query.set("high", this.filter[1]);
      }
      const response = await fetch(`${this.api}/decoder/${mode}/${this.channel}?${query}`, {
        method: "POST", signal: controller.signal, headers: mode === "freedv" ? this.audioHeaders() : {},
      });
      if (!response.ok || !response.body) throw new Error((await response.json()).error || "Decoder unavailable.");
      const input = response.body.getReader();
      const decoder = new TextDecoder();
      let pending = "";
      while (controller === this.request) {
        const {value, done} = await input.read();
        if (done || controller !== this.request) break;
        const lines = (pending + decoder.decode(value, {stream:true})).split("\n");
        pending = lines.pop();
        for (const line of lines) {
          const event = JSON.parse(line);
          if (event.type === "error") throw new Error(event.text);
          if (event.type === "retuned") {
            retuned = true;
            this.clearAudioQueue();
            this.signal.textContent = "";
            this.status.textContent = "Waiting for the updated channel tuning…";
            return;
          }
          if (event.type === "status") this.status.textContent = event.text;
          if (event.type === "text") this.append(event.text, mode);
          if (event.type === "signal") {
            const status = event.sync ? `In sync · RADE V2 ${sideband}` : `Searching for RADE V2 · ${sideband}…`;
            const signal = event.sync ? `${event.snr.toFixed(1)} dB SNR · ${event.offset.toFixed(1)} Hz offset` : "";
            if (this.status.textContent !== status) this.status.textContent = status;
            if (this.signal.textContent !== signal) this.signal.textContent = signal;
          }
          if (event.type === "audio") this.play(event.pcm);
        }
      }
      if (controller === this.request) this.status.textContent = "Decoder input ended. Select the decoder again to retry.";
    } catch (error) {
      if (controller === this.request) this.status.textContent = error.message || "Decoder input failed.";
    } finally {
      controller.abort();
      if (controller === this.request) {
        this.request = null;
        this.listen.disabled = !retuned || !this.audio;
        if (!retuned) this.stopAudio();
      }
    }
  }

  async toggleAudio() {
    if (this.audio) {
      this.stopAudio();
      return;
    }
    if (this.mode !== "freedv" || !this.request) return;
    try {
      const Audio = window.AudioContext || window.webkitAudioContext;
      const context = new Audio({latencyHint: "interactive"});
      const gain = context.createGain();
      const pan = context.createStereoPanner();
      gain.connect(pan).connect(context.destination);
      this.audio = {context, gain, pan, next: 0, sources: new Set()};
      this.listen.textContent = "Stop listening";
      this.listen.setAttribute("aria-pressed", "true");
      this.applyMix();
      await context.resume();
    } catch {
      this.stopAudio();
      this.status.textContent = "Could not start decoded audio in this browser.";
    }
  }

  stopAudio() {
    if (!this.audio) return;
    const {context} = this.audio;
    this.clearAudioQueue();
    this.audio = null;
    void context.close().catch(() => {});
    this.listen.textContent = "Listen";
    this.listen.setAttribute("aria-pressed", "false");
    this.applyMix();
  }

  clearAudioQueue() {
    if (!this.audio) return;
    for (const source of this.audio.sources) source.stop();
    this.audio.sources.clear();
    this.audio.next = 0;
  }

  setPlayback(gain, pan) {
    if (!this.audio) return;
    const now = this.audio.context.currentTime;
    this.audio.gain.gain.setTargetAtTime(gain, now, 0.02);
    this.audio.pan.pan.setTargetAtTime(pan, now, 0.025);
  }

  play(encoded) {
    if (this.audio?.context.state !== "running") return;
    const {context, gain, sources} = this.audio;
    const now = context.currentTime;
    if (this.audio.next > now + 0.4) return;
    const bytes = Uint8Array.from(atob(encoded), ch => ch.charCodeAt(0));
    const view = new DataView(bytes.buffer);
    const buffer = context.createBuffer(1, bytes.length / 2, 16000);
    const samples = buffer.getChannelData(0);
    for (let index = 0; index < samples.length; index++) samples[index] = view.getInt16(index * 2, true) / 32768;
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(gain);
    sources.add(source);
    source.onended = () => { sources.delete(source); source.disconnect(); };
    const start = this.audio.next >= now ? this.audio.next : now + 0.12;
    source.start(start);
    this.audio.next = start + buffer.duration;
  }
}

"use strict";

const find = id => document.getElementById(id);
const cards = [], primaryCards = [], secondaryCards = [];
const pinnedFobos = find("pinned-fobos");
const fobosChannels = find("fobos-channels");
const fobosBand = find("fobos-band");
const fobosBandResult = find("fobos-band-result");
const channels = find("channels");
const channelRows = find("channel-rows");
const channelSort = find("channel-sort");
const channelWindowObserver = new ResizeObserver(sizeChannelWindow);
const meterSamples = new Float32Array(8192);
const MONITOR_GROUP = "radio:MONITOR";
const AGC_MODES = new Set(["am", "sam", "usb", "lsb", "cwu", "cwl"]);
const SOURCE_SETTING = "ka9q-channel-bank-source";
const CHANNEL_ROWS_SETTING = "ka9q-channel-bank-rows";
const CHANNEL_SORT_SETTING = "ka9q-channel-bank-sort";
const FOBOS_FREQUENCY_FIELDS = "ka9q-fobos-frequency-fields";
const channelNames = new Intl.Collator(undefined, {numeric: true, sensitivity: "base"});
const template = find("channel-template");
const defaults = {mute: false, solo: false, volume: 35, pan: 0, sq: false, nb: false, notch: false,
  detector: "HYBRID", threshold: 58, hang: 1200, depth: 80, delay: 150,
  rejectTone: true, rejectImpulse: true, sensitivity: 50, notchFrequency: 1000, notchWidth: 30,
  notchRfHz: null, fmThreshold: 8, monitor: false, ctcssHighPass: false, meterScale: "dbm"};
let storage = {};
let preferredSource = MONITOR_GROUP;
let radioReady = false, demo = false, player = null;
let muteAll = false;
let bank = null, group = null, groupOptions = "", sourceKey = "";
let wanListenerId = null;
let csvBusy = false;
const csvInput = find("channel-csv");
const csvImport = find("import-channels");
const csvExport = find("export-channels");
const csvStatus = find("channel-csv-status");
const fobosSelect = find("fobos-preset");
const fobosApply = find("apply-fobos-preset");
const fobosResult = find("fobos-preset-result");
const wanStatus = find("wan-status");
let fobosBusy = false, fobosOptions = "", fobosDraft = false;
let fobosFrequencyFields = {band: null, blanked: {}};
try {
  const saved = JSON.parse(sessionStorage.getItem(FOBOS_FREQUENCY_FIELDS));
  if (typeof saved?.band === "string" && saved.blanked && typeof saved.blanked === "object") {
    fobosFrequencyFields = saved;
  }
} catch {}
try {
  preferredSource = localStorage.getItem(SOURCE_SETTING) ?? MONITOR_GROUP;
  const savedRows = localStorage.getItem(CHANNEL_ROWS_SETTING);
  if ([...channelRows.options].some(option => option.value === savedRows)) channelRows.value = savedRows;
  const savedSort = localStorage.getItem(CHANNEL_SORT_SETTING);
  if (channelSort && [...channelSort.options].some(option => option.value === savedSort)) channelSort.value = savedSort;
  storage = JSON.parse(localStorage.getItem("ka9q-channel-bank") || "{}") || {};
} catch {}
const channelSettings = Array.isArray(storage.channels) ? storage.channels : [];
const secondarySettings = Array.isArray(storage.secondaryChannels) ? storage.secondaryChannels : [];
const receiverStatus = card => card.secondary ? bank.secondary : bank;
const tuningMHz = new Intl.NumberFormat(undefined, {maximumFractionDigits: 6, useGrouping: false});
function fobosBandAvailable() {
  const frontend = bank?.secondary?.fobosFrontend;
  return !frontend?.bands || frontend.connected;
}

function audioRequestHeaders() {
  if (!bank?.wanListenerLimited) return {};
  wanListenerId ??= Array.from(crypto.getRandomValues(new Uint8Array(16)),
    value => value.toString(16).padStart(2, "0")).join("");
  return {"X-KA9Q-Listener": wanListenerId};
}

const portraitPhone = matchMedia("(orientation: portrait) and (max-width: 600px)");
portraitPhone.addEventListener("change", event => {
  if (event.matches) document.querySelector(".processor-settings:popover-open")?.hidePopover();
});
const landscapeFullscreen = find("landscape-fullscreen");
if (document.fullscreenEnabled && typeof screen.orientation?.lock === "function") {
  landscapeFullscreen.hidden = false;
  landscapeFullscreen.addEventListener("click", async () => {
    landscapeFullscreen.disabled = true;
    try {
      await document.documentElement.requestFullscreen();
      await screen.orientation.lock("landscape");
    } catch {
      if (document.fullscreenElement === document.documentElement) await document.exitFullscreen().catch(() => {});
      landscapeFullscreen.hidden = true;
    } finally {
      landscapeFullscreen.disabled = false;
    }
  });
}

function saveMix(card) {
  if (card) {
    const settings = card.secondary ? secondarySettings : channelSettings;
    settings[card.id - 1] = {...card.mix, solo: false, monitor: false};
  }
  const master = Number(find("master-volume").value);
  try { localStorage.setItem("ka9q-channel-bank", JSON.stringify({channels: channelSettings, secondaryChannels: secondarySettings, master})); } catch {}
}

function readouts(card) {
  const values = card.mix;
  const units = {volume: "%", hang: " ms", depth: " dB", delay: " ms", notchFrequency: " Hz",
    notchWidth: " Hz", fmThreshold: " dB"};
  for (const output of card.el.querySelectorAll("[data-read]")) {
    const key = output.dataset.read;
    const value = values[key];
    output.textContent = key === "pan" ? value === 0 ? "Center" : `${value < 0 ? "L" : "R"} ${Math.abs(value)}` :
      `${value}${units[key] || ""}`;
  }
  for (const button of card.el.querySelectorAll("[data-toggle]")) {
    button.setAttribute("aria-pressed", String(values[button.dataset.toggle]));
  }
  // Match the mono StereoPanner's equal-power balance, with the louder side at full color.
  const angle = (values.pan / 100 + 1) * Math.PI / 4;
  const left = Math.cos(angle), right = Math.sin(angle);
  const peak = Math.max(left, right);
  const pan = card.el.querySelector("[data-pref=pan]");
  pan.style.setProperty("--pan-left", (left / peak).toFixed(3));
  pan.style.setProperty("--pan-right", (right / peak).toFixed(3));
}

function updateSquelchStatus(card, mode) {
  const {mix, dsp, sqButton} = card;
  const fm = FM_MODES.has(mode);
  const supported = fm || VOICE_MODES.has(mode);
  const enabled = supported && mix.sq;
  const monitor = enabled && fm && mix.monitor;
  const playing = dsp && card.radio?.active && player?.context.state === "running" &&
    card.next > player.context.currentTime;
  const open = playing && (fm ? dsp.fmOpen : dsp.voice?.gate);
  let status = "Off";
  if (!supported) status = "Available in AM, SAM, USB, LSB, NFM, and WFM.";
  else if (monitor) status = "Monitor";
  else if (enabled) status = playing && dsp.status !== "SQ off" ? dsp.status : "Waiting for audio";
  sqButton.dataset.state = !enabled ? "off" : monitor ? "monitor" : open ? "open" : "waiting";
  if (sqButton.getAttribute("aria-description") !== status) {
    sqButton.title = supported
      ? `Squelch (${status}). Open squelch settings. Amber means waiting or muted, green means open, and blue means FM monitor bypass.`
      : status;
    sqButton.setAttribute("aria-description", status);
  }
}

function radioSpectrumTarget(card) {
  const {radio} = card;
  if (demo || !radioReady || !radio?.active || card.busy) return {};
  const query = new URLSearchParams({source: radio.source || ""});
  const url = `${card.api}/spectrum/${card.id}?${query}`;
  return {url, centerHz: radio.hz, mode: radio.mode, key: `${url}/${radio.hz}/${radio.mode}`};
}

function spectrumTarget(card, forPassband = false) {
  const {el, radio} = card;
  const mode = el.querySelector(".mode").value;
  if (!forPassband && !NOTCH_MODES.has(mode)) return {message: "Spectrum is unavailable in the selected mode."};
  if (demo) return {message: "Live spectrum is unavailable in demo mode."};
  if (!radioReady) return {message: "Waiting for the receiver console."};
  if (!radio?.active || card.busy || radio.mode !== mode ||
      (card.dirty && enteredFrequencyHz(card) !== radio.hz))
    return {message: "Tune the selected frequency and mode to see the live spectrum."};
  return radioSpectrumTarget(card);
}

function enteredFrequencyHz(card) {
  const {value} = card.el.querySelector(".frequency");
  return value === "" ? null : Math.round(Number(value) * card.frequencyUnitHz);
}

function canAdjustPassband(radio) {
  return Boolean(radio && (!radio.source || (radio.saved && radio.editable)));
}

function bothSidebands(radio) {
  return radio?.passbandOverride?.[0] === -5000 && radio.passbandOverride[1] === 5000;
}

function canAdjustAgc(card) {
  return AGC_MODES.has(card.radio?.mode) && canAdjustTunedChannel(card);
}

function canAdjustTunedChannel(card) {
  return canAdjustPassband(card.radio) && Boolean(spectrumTarget(card, true).url);
}

function canAdjustSampleRate(card) {
  return radioReady && !demo && !card.busy && canAdjustPassband(card.radio);
}

function syncSampleRate(card) {
  const select = card.sampleRate;
  const {radio} = card;
  const defaultRate = receiverStatus(card)?.modeRates?.[radio?.mode];
  const defaultLabel = defaultRate ? `Mode default (${defaultRate / 1000} kHz)` : "Mode default";
  if (select.options[0].text !== defaultLabel) select.options[0].text = defaultLabel;
  for (const option of select.options) {
    const disabled = option.value !== "" && Number(option.value) < defaultRate;
    if (option.disabled !== disabled) option.disabled = disabled;
  }
  const disabled = !canAdjustSampleRate(card);
  if (select.disabled !== disabled) select.disabled = disabled;
  // Avoid interrupting the browser’s open picker on each status refresh.
  const value = String(radio?.sampleRate ?? "");
  if (!card.busy && select.value !== value) select.value = value;
}

function canRecord(card) {
  return Boolean(player && radioReady && !demo && card.radio?.active && !card.busy);
}

function syncRecording(card) {
  const recording = Boolean(card.recording);
  const {recordingButton, recordingStatus} = card;
  const label = recording ? "Stop & save WAV" : "Record PCM";
  const tooltip = recording ? "Stop recording and download this channel’s 16-bit PCM WAV." :
    !player ? "Start audio before recording a channel." :
      !card.radio?.active ? "Tune this channel before recording." :
        "Record this channel’s raw PCM at the received sample rate, before browser filters and mixer settings.";
  const status = recording ? "Recording raw PCM…" : card.recordingMessage ||
    (!player ? "Start audio to record." : card.radio?.active ? "" : "Tune this channel to record.");
  recordingButton.disabled = !recording && !canRecord(card);
  if (recordingButton.textContent !== label) recordingButton.textContent = label;
  if (recordingButton.title !== tooltip) recordingButton.title = tooltip;
  if (recordingStatus.textContent !== status) recordingStatus.textContent = status;
  recordingButton.setAttribute("aria-pressed", String(recording));
  card.moreButton.toggleAttribute("data-recording", recording);
}

function finishRecording(card, download = false) {
  const recording = card.recording;
  if (!recording) return;
  card.recording = null;
  const wav = recording.wav();
  card.recordingMessage = wav ? (download ? "WAV download started." : "Recording ended.") : "No PCM received.";
  if (!wav) return;
  const link = document.createElement("a");
  const url = URL.createObjectURL(wav);
  link.href = url;
  link.download = recording.filename;
  link.textContent = recording.filename;
  link.title = `Download channel ${card.id} as 16-bit ${recording.channels === 2 ? "stereo" : "mono"} PCM at ${recording.rate / 1000} kHz.`;
  const downloads = find("recording-downloads");
  link.addEventListener("click", () => {
    // Let the browser start its download before removing the link and releasing the file.
    setTimeout(() => {
      link.remove();
      downloads.hidden = !downloads.querySelector("a");
    }, 0);
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  }, {once: true});
  if (download) {
    link.hidden = true;
    document.body.append(link);
    link.click();
  } else {
    downloads.append(link);
    downloads.hidden = false;
  }
}

function syncAgc(card) {
  const {agc, radio} = card;
  const ready = canAdjustAgc(card);
  const saved = radio?.agc;
  const live = card.pbSpectrum.frame?.agc;
  const enabled = live?.enabled ?? saved?.enabled;
  if (ready && !agc.edited && !agc.form.hidden) {
    if (enabled !== undefined) agc.state.value = enabled ? "on" : "off";
    for (const input of agc.inputs) {
      const key = input.dataset.agcField;
      const value = saved?.[key] ?? live?.[key];
      if (document.activeElement !== input) input.value = Number.isFinite(value) ? Number(value.toFixed(3)) : "";
    }
  }
  for (const button of agc.presets) {
    button.disabled = !ready;
    button.setAttribute("aria-pressed", String(button.dataset.agcProfile === saved?.profile));
  }
  agc.manual.disabled = !ready;
  agc.manual.classList.toggle("is-active", saved?.profile === "manual");
  agc.apply.disabled = agc.state.disabled = !ready;
  const manualGain = agc.state.value === "off";
  for (const input of agc.inputs) input.disabled = !ready || (input === agc.gain && !manualGain);
  agc.gain.required = manualGain;
  const status = card.busy ? "Applying receiver settings…" :
    !radio?.active ? "Tune this channel to set AGC." :
    !AGC_MODES.has(radio.mode) ? "AGC is available in AM, SAM, USB, LSB, CW-U, and CW-L." :
    !ready ? "Waiting for the tuned channel." :
    enabled === undefined ? "Waiting for radiod AGC status…" :
    `${saved ? saved.profile.toUpperCase() : "Receiver preset"} · AGC ${enabled ? "on" : "off"}`;
  if (agc.status.textContent !== status) agc.status.textContent = status;
  const levels = [];
  const headroom = live?.headroom ?? saved?.headroom;
  const threshold = live?.threshold ?? saved?.threshold;
  if (Number.isFinite(headroom)) levels.push(`Headroom ${Number(headroom.toFixed(2))} dBFS`);
  if (Number.isFinite(threshold)) levels.push(`Threshold ${Number(threshold.toFixed(2))} dB`);
  const levelText = levels.join(" · ");
  agc.levels.hidden = !ready || !agc.form.hidden || !levelText;
  if (agc.levels.textContent !== levelText) agc.levels.textContent = levelText;
}

function setupAgc(card) {
  const {el} = card;
  const form = el.querySelector(".agc-manual-fields");
  const agc = card.agc = {
    form, inputs: [...form.querySelectorAll("[data-agc-field]")], state: form.querySelector(".agc-state"),
    gain: form.querySelector("[data-agc-field=gain]"), apply: form.querySelector(".agc-apply"),
    manual: el.querySelector(".agc-manual"), presets: [...el.querySelectorAll("[data-agc-profile]")],
    status: el.querySelector(".agc-status"), levels: el.querySelector(".agc-levels"),
    feedback: el.querySelector(".agc-feedback"), edited: false,
  };
  form.id = `channel-${card.id}-agc-fields`;
  agc.manual.setAttribute("aria-controls", form.id);
  agc.manual.addEventListener("click", () => {
    form.hidden = !form.hidden;
    agc.manual.setAttribute("aria-expanded", String(!form.hidden));
    syncAgc(card);
  });
  for (const button of agc.presets) {
    button.addEventListener("click", () => void command(card, "agc", {profile: button.dataset.agcProfile}));
  }
  form.addEventListener("input", () => {
    agc.edited = true;
    agc.feedback.hidden = true;
    syncAgc(card);
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    const settings = {profile: "manual", enabled: agc.state.value === "on"};
    for (const input of agc.inputs) {
      if (!input.disabled && input.value !== "") settings[input.dataset.agcField] = input.valueAsNumber;
    }
    void command(card, "agc", settings);
  });
}

function currentNotchBand(card) {
  return card.notchBand && performance.now() - card.notchBand.received < 6500 ? card.notchBand.band : null;
}

function rememberNotchBand(card, frame, key) {
  const target = radioSpectrumTarget(card);
  if (target.key !== key || frame.centerHz !== target.centerHz || frame.mode !== target.mode) return;
  card.notchBand = {key, band: frame.passband, received: performance.now()};
  processingUI(card);
}

async function refreshNotchBand(card) {
  if (!card.mix.notch || !Number.isFinite(card.mix.notchRfHz) || !NOTCH_MODES.has(card.radio?.mode)) return;
  const target = radioSpectrumTarget(card);
  if (!target.url || card.bandRequest || card.spectrum.view?.key === target.key || card.pbSpectrum.view?.key === target.key ||
      (card.notchBand?.key === target.key && performance.now() - card.notchBand.received < 2300)) return;
  const controller = new AbortController();
  card.bandRequest = controller;
  try {
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(2200)]);
    const response = await fetch(`${target.url}&view=passband`, {signal, cache: "no-store"});
    if (response.ok) rememberNotchBand(card, await response.json(), target.key);
  } catch {
    // Let stale edges expire if the receiver drops out.
  } finally {
    if (card.bandRequest === controller) card.bandRequest = null;
  }
}

function clearNotchBand(card) {
  card.bandRequest?.abort();
  card.bandRequest = null;
  card.notchBand = null;
}

function processingUI(card) {
  const modeControl = card.el.querySelector(".mode");
  const selectedMode = modeControl.value;
  const mode = card.radio?.active ? card.radio.mode : selectedMode;
  const receivingStereo = player && card.dsp && card.audioChannels === 2 &&
    card.radio?.active && card.radio.stereo && radioReady;
  const stereo = receivingStereo && selectedMode === "wfm" && mode === "wfm" &&
    !card.busy && !(card.secondary && fobosBusy) &&
    (!card.dirty || enteredFrequencyHz(card) === card.radio.hz);
  modeControl.toggleAttribute("data-stereo", Boolean(stereo));
  const wfmOption = modeControl.querySelector("option[value=wfm]");
  const wfmLabel = stereo ? "STE" : "WFM";
  if (wfmOption && wfmOption.textContent !== wfmLabel) wfmOption.textContent = wfmLabel;
  const fixedMode = card.fobosBand && receiverStatus(card)?.fobosFrontend?.fixedMode;
  modeControl.title = stereo ? "WFM stereo detected by radiod." :
    selectedMode === "wfm" ? "WFM shows STE when stereo is active." :
      fixedMode ? `This band uses ${fixedMode.toUpperCase()}.` : "";
  const voice = VOICE_MODES.has(mode), notch = NOTCH_MODES.has(selectedMode), fm = FM_MODES.has(mode);
  const {el, mix, dsp, nbButton, notchButton, repairCount} = card;
  card.sqEnabled.disabled = !voice && !fm;
  card.nbEnabled.disabled = !voice;
  card.notchEnabled.disabled = !notch;
  card.notchEnabled.checked = mix.notch;
  el.querySelector(".voice-settings").hidden = !voice;
  el.querySelector(".fm-settings").hidden = !fm;
  const ctcssFilter = el.querySelector(".ctcss-filter");
  if (ctcssFilter) ctcssFilter.hidden = mode !== "nfm";
  el.querySelector(".nb-settings").hidden = !voice;
  el.querySelector(".notch-content").hidden = !notch;
  el.querySelector(".sq-note").hidden = voice || fm;
  el.querySelector(".nb-note").hidden = voice;
  el.querySelector(".notch-note").hidden = notch;
  nbButton.dataset.state = voice && mix.nb ? "on" : "off";
  const nbStatus = !voice ? "Available in AM, SAM, USB, and LSB." : mix.nb ? "On" : "Off";
  nbButton.title = voice ? `Noise blanker (${nbStatus}). Open noise blanker settings.` : nbStatus;
  nbButton.setAttribute("aria-description", nbStatus);
  const locked = Number.isFinite(mix.notchRfHz);
  const band = currentNotchBand(card);
  const rfAudio = locked ? notchAudioFrequency(band, mix.notchRfHz - card.radio?.hz, 1, Infinity) : null;
  const rfLabel = locked ? `${(mix.notchRfHz / 1000).toFixed(3)} kHz RF` : "";
  notchButton.dataset.state = !notch || !mix.notch ? "off" : locked && rfAudio === null ? "standby" : "on";
  const notchStatus = !notch ? "Available in USB, LSB, CW-U, and CW-L." : !mix.notch ? "Off" :
    locked ? `${rfLabel} · ${rfAudio === null ? "Standby" : "Active"}` : `${mix.notchFrequency} Hz audio`;
  notchButton.title = notch ? `Notch filter (${notchStatus}). Open notch filter settings.` : notchStatus;
  notchButton.setAttribute("aria-description", notchStatus);
  const lockNote = el.querySelector(".notch-lock");
  lockNote.hidden = !locked;
  if (locked) lockNote.textContent = `RF lock ${rfLabel} · ${rfAudio === null ? "Standby" : `${rfAudio} Hz audio`}`;
  const sidebands = el.querySelector(".sideband-toggle");
  const ssb = selectedMode === "usb" || selectedMode === "lsb";
  const adjustable = canAdjustPassband(card.radio);
  const wide = bothSidebands(card.radio);
  sidebands.hidden = !ssb;
  sidebands.disabled = !adjustable || !spectrumTarget(card).url;
  sidebands.setAttribute("aria-pressed", String(wide));
  sidebands.textContent = wide ? "Restore passband" : "Both sidebands";
  sidebands.title = card.radio?.locked ? "This group’s receive passband is read-only." :
    !adjustable ? "Tune & save this MONITOR slot or use a manual tuner to widen its passband." :
    wide ? "Restore the original receive passband." : "Receive from −5 to +5 kHz without changing the tuned frequency or mode.";
  const more = card.moreButton;
  more.disabled = !card.recording && (!radioReady || demo || (!adjustable && !card.radio?.active));
  more.dataset.state = card.radio?.passbandOverride || card.decoder.mode ? "on" : "off";
  more.title = demo ? "Recording and receiver settings require a live receiver." :
    card.recording ? "Recording PCM. Open More to stop and save." :
      card.decoder.mode ? `${DECODER_NAMES[card.decoder.mode]} decoder selected. Open More for decoder controls.` :
      !adjustable ? "Open the meter, PCM recording, and decoders for this channel." :
        card.radio?.passbandOverride ? "Custom passband active. Open More for the meter, passband, and recording controls." :
          "Open the meter, decoders, recording, passband, AGC, and sample rate settings.";
  more.setAttribute("aria-description", card.recording ? "Recording PCM" :
    card.decoder.mode ? `${DECODER_NAMES[card.decoder.mode]} selected` : !adjustable ? "Meter, recording, and decoders" :
    card.radio?.passbandOverride ? "Custom passband active" : "Original passband");
  el.querySelector(".more-settings").hidden = !adjustable || mode === "wfm";
  el.querySelector(".sample-rate-control").hidden = !adjustable;
  repairCount.textContent = `${dsp?.repaired || 0} impulses repaired`;
  updateSquelchStatus(card, mode);
  card.spectrum.sync();
  card.pbSpectrum.sync();
  syncAgc(card);
  syncSampleRate(card);
  syncRecording(card);
  card.decoder.sync();
}

function applyMix() {
  const hasSolo = cards.some(card => card.radio?.active && card.mix.solo);
  find("clear-solo").disabled = !cards.some(card => !card.el.hidden && card.mix.solo);
  const master = Number(find("master-volume").value);
  const masterGain = muteAll ? 0 : master / 100;
  find("master-label").textContent = `${master}%`;
  const now = player?.context.currentTime;
  if (player) player.master.gain.setTargetAtTime(masterGain, now, 0.03);
  for (const card of cards) {
    const on = card.radio?.active && !card.mix.mute && (!hasSolo || card.mix.solo);
    const gain = on ? card.mix.volume / 100 : 0;
    const pan = card.mix.pan / 100;
    card.decoder.setPlayback(gain * masterGain, pan);
    if (player) {
      card.gain.gain.setTargetAtTime(card.decoder.audio ? 0 : gain, now, 0.015);
      card.pan.pan.setTargetAtTime(pan, now, 0.025);
    }
  }
}

function syncName(card) {
  if (card.fobosBand) return;
  const source = card.radio.source ?? "";
  if (card.nameSource !== source) {
    card.nameSource = source;
    card.nameDirty = false;
    card.nameError.hidden = true;
  }
  const names = receiverStatus(card)?.names;
  card.nameInput.readOnly = card.radio.locked || !radioReady || !names || Boolean(card.namePending);
  card.nameInput.title = card.radio.locked ? "Channel names in this group are read-only." : card.nameTitle;
  card.name = names?.[source]?.[card.id] ?? "";
  if (!card.nameDirty && card.nameInput.value !== card.name) card.nameInput.value = card.name;
}

async function saveName(card) {
  if (!card.nameDirty || card.nameInput.readOnly) return;
  const source = card.nameSource;
  const name = card.nameInput.value.trim();
  card.namePending = true;
  card.nameError.hidden = true;
  syncName(card);
  try {
    const response = await fetch(`${card.api}/channel-names`, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({source, channel: card.id, name}), signal: AbortSignal.timeout(5000),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    const names = receiverStatus(card).names[source] ??= {};
    if (result.name) names[card.id] = result.name;
    else delete names[card.id];
    if (card.nameSource === source) card.nameDirty = false;
  } catch (error) {
    if (card.nameSource === source) {
      card.nameError.textContent = error.message || "Could not save the channel name.";
      card.nameError.hidden = false;
    }
  } finally {
    card.namePending = false;
    syncName(card);
    orderChannelRows();
  }
}

function saveFobosFrequencyFields() {
  try { sessionStorage.setItem(FOBOS_FREQUENCY_FIELDS, JSON.stringify(fobosFrequencyFields)); } catch {}
}

function syncFobosFrequencyBand() {
  const radio = bank.secondary;
  const frontend = radio?.fobosFrontend;
  const band = frontend?.bands && frontend.selected;
  if (!band || band === fobosFrequencyFields.band) return;
  const blanked = fobosFrequencyFields.band
    ? Object.fromEntries(radio.channels.map(({id, hz}) => [id, hz])) : {};
  fobosFrequencyFields = {band, blanked};
  saveFobosFrequencyFields();
  for (const card of secondaryCards) {
    card.dirty = false;
    card.refreshInputs = true;
  }
}

function revealFobosFrequency(id) {
  if (!Object.hasOwn(fobosFrequencyFields.blanked, id)) return;
  delete fobosFrequencyFields.blanked[id];
  saveFobosFrequencyFields();
}

function syncFrequencyControl(card, radioBank) {
  const frontend = card.fobosBand ? radioBank.fobosFrontend : null;
  const choices = frontend?.frequencyChoicesHz;
  const frequency = choices?.length ? card.frequencySelect : card.frequencyInput;
  const displayed = card.el.querySelector(".frequency");
  if (frequency !== displayed) {
    if (choices?.length) {
      const placeholder = new Option("Select", "", true, true);
      placeholder.disabled = true;
      const options = choices.map(hz => {
        const mhz = (hz / 1e6).toFixed(3);
        return new Option(mhz, mhz);
      });
      frequency.replaceChildren(placeholder, ...options);
    }
    displayed.replaceWith(frequency);
    card.dirty = false;
    card.refreshInputs = true;
  }
  const limits = frontend?.frequencyEntryLimitsHz ?? radioBank.frequencyLimitsHz;
  if (frequency === card.frequencyInput && limits) {
    const [low, high] = limits;
    const step = frontend?.frequencyStepHz;
    frequency.min = (step ? Math.ceil(low / step) * step : low) / card.frequencyUnitHz;
    frequency.max = (step ? Math.floor(high / step) * step : high) / card.frequencyUnitHz;
    if (card.fobosBand) {
      frequency.step = step ? step / card.frequencyUnitHz : "0.000001";
      frequency.title = step ? `Enter a frequency in MHz on a ${step / 1000} kHz boundary.` :
        frontend.frequencyEntryLimitsHz ? "Enter a frequency in MHz. Tuning outside the current range moves the Fobos center for all six channels." :
          "Enter a frequency in MHz.";
    }
  }
  return frequency;
}

function syncCard(card, data) {
  const previous = card.radio;
  const changed = !previous || previous.hz !== data.hz || previous.mode !== data.mode ||
    previous.active !== data.active || previous.source !== data.source;
  card.radio = data;
  syncName(card);
  const el = card.el;
  const radioBank = receiverStatus(card);
  const limits = radioBank.frequencyLimitsHz;
  let blankFrequency = card.fobosBand && Object.hasOwn(fobosFrequencyFields.blanked, card.id);
  if (blankFrequency && radioBank.fobosFrontend.selected && data.active &&
      data.hz !== fobosFrequencyFields.blanked[card.id]) {
    revealFobosFrequency(card.id);
    blankFrequency = false;
  }
  const frequency = syncFrequencyControl(card, radioBank);
  const mode = el.querySelector(".mode");
  if (!card.dirty && (changed || card.refreshInputs)) {
    const hz = blankFrequency ? null : data.hz;
    if (frequency === card.frequencySelect) {
      const listed = radioBank.fobosFrontend.frequencyChoicesHz.includes(hz);
      frequency.options[0].text = hz != null && !listed ? tuningMHz.format(hz / 1e6) : "Select";
      frequency.value = listed ? (hz / 1e6).toFixed(3) : "";
    } else frequency.value = hz == null ? "" : hz / card.frequencyUnitHz;
    if (data.mode && ![...mode.options].some(option => option.value === data.mode)) {
      mode.querySelector("[data-group-mode]")?.remove();
      const option = new Option(data.mode.toUpperCase(), data.mode);
      option.dataset.groupMode = "true";
      mode.add(option);
    }
    mode.value = data.mode || radioBank.modes[0];
    if (!data.source) mode.querySelector("[data-group-mode]")?.remove();
    card.refreshInputs = false;
  }
  if (!card.dirty && data.hz == null && card.fobosBand) {
    const {selected, bands} = radioBank.fobosFrontend;
    if (bands[selected]) mode.value = bands[selected];
  }
  const fixedMode = card.fobosBand && radioBank.fobosFrontend.fixedMode;
  if (fixedMode && mode.value !== fixedMode) mode.value = fixedMode;
  const readOnly = Boolean(data.source) && !data.editable;
  const stale = (!data.source || data.saved) && data.active && !demo &&
    (!data.updated || Date.now() / 1000 - data.updated > 7);
  el.classList.toggle("is-tuned", data.active);
  el.classList.toggle("is-stale", stale);
  el.querySelector(".channel-state").textContent = card.busy ? "Applying…" : stale ? "Waiting for radio" :
    data.saved ? "Saved" : data.source ? (data.active ? "Linked" : "Empty") : data.active ? "Tuned" : "Standby";
  el.querySelector(".rf-snr").textContent = stale || data.snr == null ? "— dB SNR" :
    data.snr <= -99 ? "Below noise" : `${data.snr.toFixed(1)} dB SNR`;
  const tuningBusy = card.busy || (card.secondary && fobosBusy);
  if (frequency === card.frequencySelect) {
    const disabled = readOnly || tuningBusy;
    if (frequency.disabled !== disabled) frequency.disabled = disabled;
  } else frequency.readOnly = readOnly || tuningBusy;
  mode.disabled = Boolean(fixedMode) || readOnly || tuningBusy;
  const tune = el.querySelector(".tune"), release = el.querySelector(".release");
  el.classList.toggle("is-linked", readOnly);
  tune.hidden = release.hidden = readOnly;
  tune.textContent = data.editable ? "Tune & save" : "Tune";
  tune.title = data.editable ? "Apply this frequency and mode and save them in MONITOR." :
    "Apply the frequency and mode to this tuner.";
  tune.disabled = readOnly || tuningBusy || !radioReady || !limits;
  release.textContent = data.editable ? "Default" : "Release";
  release.title = data.editable ? "Clear the saved override and restore the receiver’s configured frequency and mode." :
    "Stop listening on this manual tuner and let its radio lease expire.";
  release.disabled = readOnly || tuningBusy || !radioReady || (data.editable ? !data.saved : !data.active);
  if (changed) {
    finishRecording(card);
    card.decoder.resetCw();
    resetChannelAudio(card);
    clearNotchBand(card);
    card.pbSpectrum.resetDraft();
    card.agc.form.reset();
    card.agc.edited = false;
    card.agc.feedback.hidden = true;
    card.sampleRateFeedback.hidden = true;
  }
  processingUI(card);
}

async function command(card, action, settings) {
  const source = card.radio?.source;
  if ((source && !card.radio.editable) || card.busy || !radioReady || (card.secondary && fobosBusy)) return;
  const view = card.radio.source;
  const band = card.fobosBand && fobosFrequencyFields.band;
  const changingPassband = action === "passband";
  const changingAgc = action === "agc";
  const changingRate = action === "sample-rate";
  if (changingPassband && (!canAdjustPassband(card.radio) || !spectrumTarget(card, settings !== undefined).url)) return;
  if (changingAgc && !canAdjustAgc(card)) return;
  if (changingRate && !canAdjustSampleRate(card)) return;
  if (action === "tune" || action === "release" || action === "reset") finishRecording(card);
  const error = changingRate ? card.sampleRateFeedback : changingAgc ? card.agc.feedback :
    card.el.querySelector(settings !== undefined ? ".pb-feedback" :
    changingPassband ? ".passband-feedback" : ".channel-error");
  error.hidden = true;
  card.busy = true;
  if (card.fobosBand) syncFobosControls();
  syncCard(card, card.radio);
  try {
    const request = {action, frequency: card.el.querySelector(".frequency").value,
      mode: card.el.querySelector(".mode").value};
    if (card.fobosBand && request.frequency !== "") request.frequency = String(enteredFrequencyHz(card) / 1000);
    if (changingPassband) {
      if (settings === undefined) request.wide = !bothSidebands(card.radio);
      else request.edges = settings;
    }
    if (changingAgc) request.agc = settings;
    if (changingRate) {
      const {hz, mode} = card.radio;
      request.frequency = hz === null ? null : String(hz / 1000);
      request.mode = mode;
      request.sampleRate = settings;
    }
    if (source) request.source = source;
    const response = await fetch(`${card.api}/channels/${card.id}`, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(request),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    if (card.radio.source === view && !changingPassband && !changingAgc && !changingRate) {
      if (band && band === fobosFrequencyFields.band && action === "tune") revealFobosFrequency(card.id);
      card.dirty = false;
      card.refreshInputs = true;
    }
    const radioBank = receiverStatus(card);
    const rows = source ? radioBank.monitor : radioBank.channels;
    rows[card.id - 1] = result;
    if (changingPassband && card.radio.source === view) {
      clearNotchBand(card);
      card.pbSpectrum.resetDraft();
    }
    if (changingAgc && card.radio.source === view) {
      card.agc.edited = false;
      if (settings.profile !== "manual") {
        card.agc.form.hidden = true;
        card.agc.manual.setAttribute("aria-expanded", "false");
      }
    }
  } catch (problem) {
    if (card.radio.source === view) {
      error.textContent = problem.message;
      error.hidden = false;
    }
  } finally {
    card.busy = false;
    if (card.fobosBand) syncFobosControls();
    renderBank();
  }
}

function createCard(id, secondary) {
  const el = template.content.firstElementChild.cloneNode(true);
  const number = String(id).padStart(2, "0");
  const radioBank = secondary ? bank.secondary : bank;
  const bandChannel = Boolean(radioBank.fobosFrontend?.bands);
  const label = bandChannel ? "Fubos" : (bank.secondary ? radioBank.receiverName : "Channel");
  el.querySelector(".channel-label").textContent = bandChannel ? "Channel" : label;
  el.querySelector(".channel-number").textContent = number;
  el.querySelector(".more-title").textContent = `${label} ${number} settings`;
  const settings = secondary ? secondarySettings : channelSettings;
  const mix = {...defaults, ...settings[id - 1], solo: false, monitor: false};
  const frequency = el.querySelector(".frequency");
  if (secondary) frequency.placeholder = "";
  const mode = el.querySelector(".mode");
  for (const option of [...mode.options]) {
    if (!radioBank.modes.includes(option.value)) option.remove();
  }
  const nameInput = el.querySelector(".channel-name");
  const api = secondary ? "/secondary/api" : "/api";
  const card = {id, api, secondary, mix, el, frequencyInput: frequency,
    nameInput, nameTitle: nameInput.title, nameError: el.querySelector(".channel-name-error"),
    fobosBand: bandChannel, frequencyUnitHz: bandChannel ? 1e6 : 1000,
    nodes: new Set(), dirty: false, busy: false,
    meter: el.querySelector(".meter i"), rightMeter: el.querySelector(".meter-right i"),
    recordingButton: el.querySelector(".recording-toggle"), recordingStatus: el.querySelector(".recording-status"),
    sqButton: el.querySelector("[data-settings=sq]"), nbButton: el.querySelector("[data-settings=nb]"),
    notchButton: el.querySelector("[data-settings=notch]"), moreButton: el.querySelector("[data-settings=more]"),
    sqEnabled: el.querySelector("[data-pref=sq]"), nbEnabled: el.querySelector("[data-pref=nb]"),
    notchEnabled: el.querySelector("[data-pref=notch]"),
    nbPanel: el.querySelector("[data-processor=nb]"), repairCount: el.querySelector(".repair-count")};
  if (bandChannel) {
    const frequencyLabel = frequency.closest("label");
    frequencyLabel.title = "Receive frequency in megahertz, with up to six decimal places.";
    frequencyLabel.querySelector("span").textContent = "MHz";
    const frequencySelect = document.createElement("select");
    frequencySelect.className = "frequency";
    frequencySelect.required = true;
    frequencySelect.title = "Choose a NOAA Weather Radio frequency in MHz.";
    card.frequencySelect = frequencySelect;
    nameInput.hidden = true;
  }
  card.decoder = new ChannelDecoderPanel(el.querySelector(".decoder-panel"), id, () => ({
    ...card.radio, source: card.radio?.source || "", ready: radioReady, demo, audio: Boolean(player),
    available: receiverStatus(card)?.decoders, shift: card.pbSpectrum?.frame?.passband?.shiftHz,
  }), applyMix, api, audioRequestHeaders);
  el.querySelector(".decoder-buttons").addEventListener("click", () => processingUI(card));
  card.recordingButton.addEventListener("click", () => {
    if (card.recording) finishRecording(card, true);
    else if (canRecord(card)) {
      card.recordingMessage = "";
      card.recording = new PcmRecording(card.radio.hz, card.radio.mode, card.id);
    }
    processingUI(card);
  });
  for (const button of el.querySelectorAll("[data-settings]")) {
    const key = button.dataset.settings;
    const panel = el.querySelector(`[data-processor=${key}]`);
    panel.id = `${secondary ? "secondary-" : ""}channel-${id}-${key}-settings`;
    button.setAttribute("popovertarget", panel.id);
    panel.querySelector(".processor-close").setAttribute("popovertarget", panel.id);
  }
  setupAgc(card);
  card.sampleRate = el.querySelector(".sample-rate");
  card.sampleRateFeedback = el.querySelector(".sample-rate-feedback");
  for (const rate of radioBank.sampleRates) card.sampleRate.add(new Option(`${rate / 1000} kHz`, rate));
  card.sampleRate.addEventListener("change", () => {
    const value = card.sampleRate.value;
    void command(card, "sample-rate", value === "" ? null : Number(value));
  });
  card.spectrum = new NotchSpectrum(el.querySelector(".notch-panel"), () => spectrumTarget(card),
    () => ({enabled: mix.notch, center: mix.notchFrequency, width: mix.notchWidth, rfHz: mix.notchRfHz}),
    rfHz => {
      mix.notch = true;
      mix.notchRfHz = rfHz;
      saveMix(card);
      readouts(card);
      processingUI(card);
    },
    (frame, key) => rememberNotchBand(card, frame, key));
  const morePanel = el.querySelector(".passband-panel");
  morePanel.addEventListener("beforetoggle", event => {
    if (event.newState === "open") {
      for (const section of morePanel.querySelectorAll(".more-settings > details")) section.open = false;
    }
  });
  const passbandSection = morePanel.querySelector(".passband-section");
  const meterSection = morePanel.querySelector(".signal-meter-panel");
  const signalMeter = new SignalMeter(meterSection, mix.meterScale, scale => {
    mix.meterScale = scale;
    saveMix(card);
  });
  card.pbSpectrum = new PassbandSpectrum(morePanel, () => {
    const adjustable = canAdjustPassband(card.radio);
    if (!adjustable && !meterSection.open) return {message: "This passband is read-only."};
    if (card.radio?.source?.startsWith("extra:")) return {message: "RF readings are unavailable for this PCM source."};
    const target = spectrumTarget(card, true);
    if (!target.url) return target;
    return adjustable && card.radio.mode !== "wfm" && passbandSection.open ? target : {...target, url: `${target.url}&view=passband`};
  }, (frame, key) => rememberNotchBand(card, frame, key),
  () => Boolean(card.radio?.passbandOverride), edges => command(card, "passband", edges), signalMeter);
  for (const section of [passbandSection, meterSection]) {
    section.addEventListener("toggle", () => {
      card.pbSpectrum.sync();
      card.pbSpectrum.draw();
    });
  }
  el.querySelector(".sideband-toggle").addEventListener("click", () => void command(card, "passband"));
  nameInput.setAttribute("aria-label", `Name for channel ${number}`);
  nameInput.addEventListener("input", () => { card.nameDirty = true; });
  nameInput.addEventListener("change", () => void saveName(card));
  nameInput.addEventListener("keydown", event => {
    if (event.isComposing) return;
    if (event.key === "Enter") {
      event.preventDefault();
      void saveName(card);
    } else if (event.key === "Escape" && !card.namePending) {
      card.nameDirty = false;
      card.nameError.hidden = true;
      syncName(card);
    }
  });
  for (const input of el.querySelectorAll("[data-pref]")) {
    const key = input.dataset.pref;
    if (input.type === "checkbox") input.checked = Boolean(mix[key]);
    else {
      input.value = mix[key];
      if (input.type === "range" || input.type === "number") mix[key] = Number(input.value);
    }
    input.addEventListener("input", () => {
      mix[key] = input.type === "checkbox" ? input.checked :
        input.type === "range" || input.type === "number" ? Number(input.value) : input.value;
      if (key === "notchFrequency") mix.notchRfHz = null;
      saveMix(card);
      readouts(card);
      processingUI(card);
      applyMix();
    });
  }
  const markTuningDraft = () => {
    card.dirty = true;
    processingUI(card);
  };
  for (const input of [frequency, mode]) input.addEventListener("input", markTuningDraft);
  card.frequencySelect?.addEventListener("change", markTuningDraft);
  for (const toggle of el.querySelectorAll("[data-toggle]")) toggle.addEventListener("click", () => {
    const key = toggle.dataset.toggle;
    mix[key] = !mix[key];
    readouts(card);
    saveMix(card);
    applyMix();
  });
  el.querySelector("form").addEventListener("submit", event => { event.preventDefault(); void command(card, "tune"); });
  el.querySelector(".release").addEventListener("click", () => void command(card, card.radio?.editable ? "reset" : "release"));
  if (player) connectChannelAudio(card, player);
  readouts(card);
  processingUI(card);
  return card;
}

function sizeChannelWindow() {
  const rows = [...channels.children].filter(row => !row.hidden);
  const last = rows[Math.min(rows.length, Number(channelRows.value)) - 1];
  if (!last) return;
  const height = last.getBoundingClientRect().bottom - rows[0].getBoundingClientRect().top;
  channels.style.setProperty("--channel-window-height", `${Math.ceil(height)}px`);
}

function observeChannelWindow() {
  channelWindowObserver.disconnect();
  const visible = [...channels.children].filter(row => !row.hidden);
  for (const row of visible.slice(0, Number(channelRows.value))) channelWindowObserver.observe(row);
  sizeChannelWindow();
}

function resizeBank(channelCards, count, secondary = false) {
  if (channelCards.length === count) return false;
  while (channelCards.length > count) {
    const card = channelCards.pop();
    finishRecording(card);
    card.decoder.stop();
    card.spectrum.stop();
    card.pbSpectrum.stop();
    clearNotchBand(card);
    clearAudioMeter(card);
    resetChannelAudio(card);
    card.gain?.disconnect();
    card.pan?.disconnect();
    card.el.remove();
  }
  while (channelCards.length < count) channelCards.push(createCard(channelCards.length + 1, secondary));
  return true;
}

function arrangeCards() {
  cards.length = 0;
  for (let index = 0; index < Math.max(primaryCards.length, secondaryCards.length); index++) {
    if (primaryCards[index]) cards.push(primaryCards[index]);
    if (secondaryCards[index]) cards.push(secondaryCards[index]);
  }
}

function orderChannelRows(resized = false) {
  const sort = channelSort?.value;
  const ordered = cards.filter(card => !card.fobosBand);
  if (sort === "name" || sort === "tuned") ordered.sort((first, second) => {
    if (sort === "tuned") {
      const tuned = Number(Boolean(second.radio?.active)) - Number(Boolean(first.radio?.active));
      if (tuned) return tuned;
    }
    return Number(!first.name) - Number(!second.name) || channelNames.compare(first.name ?? "", second.name ?? "");
  });
  // Reorder around the row with an open popover or focus so its controls stay open.
  const fixedRow = channels.querySelector(".processor-settings:popover-open")?.closest(".channel") ??
    document.activeElement?.closest(".channel");
  let next = null;
  let changed = resized;
  for (let i = ordered.length - 1; i >= 0; i--) {
    const row = ordered[i].el;
    if (row !== fixedRow && (row.parentElement !== channels || row.nextElementSibling !== next)) {
      channels.insertBefore(row, next);
      changed = true;
    }
    next = row;
  }
  if (changed) observeChannelWindow();
}

function clearAudioMeter(card) {
  const meter = card.audioMeter;
  if (meter) meter.pan.disconnect(meter.splitter);
  card.audioMeter = null;
}

function peakMeterPercent(analyser) {
  if (!analyser) return 0;
  analyser.getFloatTimeDomainData(meterSamples);
  let peak = 0;
  for (const sample of meterSamples) peak = Math.max(peak, Math.abs(sample));
  return Math.round(100 * clip(1 + 20 * Math.log10(Math.max(0.00001, peak)) / 55));
}

function updateAudioMeter(card) {
  const pan = card.radio?.active ? card.decoder.audio?.pan ?? (player ? card.pan : null) : null;
  if (pan !== (card.audioMeter?.pan ?? null)) {
    clearAudioMeter(card);
    if (pan) {
      const splitter = pan.context.createChannelSplitter(2);
      pan.connect(splitter);
      const analysers = [0, 1].map(index => {
        const analyser = pan.context.createAnalyser();
        analyser.fftSize = meterSamples.length;
        splitter.connect(analyser, index);
        return analyser;
      });
      card.audioMeter = {pan, splitter, analysers};
    }
  }
  card.meter.style.width = `${peakMeterPercent(card.audioMeter?.analysers[0])}%`;
  card.rightMeter.style.width = `${peakMeterPercent(card.audioMeter?.analysers[1])}%`;
}

function resetChannelAudio(card) {
  for (const node of card.nodes) node.stop();
  card.nodes.clear();
  card.used = card.next = 0;
  card.dsp = null;
}

function connectChannelAudio(card, {context, master}) {
  card.gain = context.createGain();
  card.gain.gain.value = 0;
  card.pan = context.createStereoPanner();
  card.gain.connect(card.pan).connect(master);
}

function schedule(card, rate, audioChannels, bytes, stream) {
  if (!card.radio?.active) return;
  if (card.recording && !card.recording.append(rate, bytes, audioChannels)) {
    finishRecording(card);
    processingUI(card);
  }
  if (card.rate !== rate || card.audioChannels !== audioChannels || !card.dsp) {
    resetChannelAudio(card);
    card.rate = rate;
    card.audioChannels = audioChannels;
    card.dsp = new ChannelDSP(rate);
    card.buffer = new Float32Array(rate / 10);
    card.rightBuffer = audioChannels === 2 ? new Float32Array(rate / 10) : null;
  }
  const source = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const {buffer: left, rightBuffer: right} = card;
  for (let offset = 0; offset < bytes.length; offset += audioChannels * 2) {
    left[card.used] = source.getInt16(offset, true) / 32768;
    if (right) right[card.used] = source.getInt16(offset + 2, true) / 32768;
    if (++card.used < left.length) continue;
    card.used = 0;
    card.decoder.feedCw(rate, left);
    const context = player.context;
    const now = context.currentTime;
    if (card.next < now + 0.01) card.next = now + 0.16;
    if (card.next > now + 0.65) continue;
    card.dsp.process(left, card.mix, card.radio, currentNotchBand(card), right);
    const audio = context.createBuffer(audioChannels, left.length, rate);
    audio.copyToChannel(left, 0);
    if (right) audio.copyToChannel(right, 1);
    const node = context.createBufferSource();
    node.buffer = audio;
    node.connect(card.gain);
    card.nodes.add(node);
    node.onended = () => { card.nodes.delete(node); node.disconnect(); };
    node.start(card.next);
    card.next += audio.duration;
    if (!stream.heard) {
      stream.heard = true;
      audioStatus(player);
    }
  }
}

function stopAudio(message = "Audio stopped") {
  if (player) {
    const current = player;
    player = null;
    for (const stream of current.streams) stream.abort.abort();
    void current.context.close().catch(() => {});
  }
  for (const card of cards) {
    finishRecording(card);
    card.decoder.stopAudio();
    card.nodes.clear();
    card.used = card.next = 0;
    card.dsp = null;
    updateAudioMeter(card);
    processingUI(card);
  }
  find("speaker").textContent = "Start audio";
  find("audio-status").textContent = message;
}

function primaryAudioStream() {
  return {
    name: bank.receiverName || bank.radio, cards: primaryCards,
    url: group ? `/api/audio?group=${encodeURIComponent(group.id)}&layout=full` : "/api/audio?format=2",
    slotBytes: group ? 4 : 1, abort: new AbortController(),
  };
}

function reconnectPrimaryAudio(current) {
  current.streams[0].abort.abort();
  const stream = primaryAudioStream();
  current.streams[0] = stream;
  if (current.started) {
    audioStatus(current);
    void readAudio(current, stream);
  }
}

async function startAudio() {
  if (demo) return;
  const Audio = window.AudioContext || window.webkitAudioContext;
  if (!Audio) throw new Error("This browser does not support speaker playback.");
  const context = new Audio({latencyHint: "interactive"});
  const master = context.createGain();
  master.gain.value = 0;
  const limiter = context.createDynamicsCompressor();
  limiter.threshold.value = -8;
  limiter.knee.value = 4;
  limiter.ratio.value = 12;
  limiter.attack.value = 0.004;
  limiter.release.value = 0.12;
  master.connect(limiter).connect(context.destination);
  const streams = [primaryAudioStream()];
  if (secondaryCards.length) streams.push({
    name: bank.secondary.receiverName, cards: secondaryCards, url: "/secondary/api/audio?format=2", slotBytes: 1,
    abort: new AbortController(),
  });
  const current = {context, master, streams, started: false};
  player = current;
  for (const card of cards) {
    connectChannelAudio(card, current);
    syncRecording(card);
    card.decoder.sync();
  }
  applyMix();
  find("speaker").textContent = "Stop audio";
  find("audio-status").textContent = "Connecting audio…";
  await context.resume();
  if (player !== current) return;
  current.started = true;
  audioStatus(current);
  for (const stream of streams) void readAudio(current, stream);
}

function audioStatus(current) {
  const streams = current.streams.filter(stream => stream.cards !== secondaryCards || fobosBandAvailable());
  const live = streams.filter(stream => stream.heard && !stream.error);
  const pending = streams.filter(stream => !stream.heard && !stream.error);
  const errors = streams.filter(stream => stream.error).map(stream => `${stream.name}: ${stream.error}`);
  if (errors.length === streams.length) {
    const error = streams[0].error;
    stopAudio(streams.every(stream => stream.error === error) ? error : errors.join(" · "));
    return;
  }
  const status = live.length ?
    (streams.length === 1 ? "Live audio · all tuned channels" : `Live audio · ${live.map(stream => stream.name).join(" + ")}`) :
    "Waiting for tuned channel audio…";
  const waiting = live.length && pending.length ? [`Waiting for ${pending.map(stream => stream.name).join(" + ")}`] : [];
  find("audio-status").textContent = [status, ...waiting, ...errors].join(" · ");
}

async function readAudio(current, stream) {
  const {url, slotBytes, cards, abort: {signal}} = stream;
  const active = () => player === current && !signal.aborted;
  try {
    const response = await fetch(url, {cache: "no-store", signal, headers: audioRequestHeaders()});
    if (!response.ok || !response.body) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.error || "Could not connect to the audio stream.");
    }
    const stereo = response.headers.get("X-KA9Q-PCM-Format") === "2";
    const headerSize = slotBytes + (stereo ? 5 : 4);
    const reader = response.body.getReader();
    let pending = new Uint8Array(0);
    while (active()) {
      const {value, done} = await reader.read();
      if (done || !active()) break;
      const bytes = new Uint8Array(pending.length + value.length);
      bytes.set(pending);
      bytes.set(value, pending.length);
      const view = new DataView(bytes.buffer);
      let i = 0;
      while (i + headerSize <= bytes.length) {
        const channel = slotBytes === 4 ? view.getUint32(i) : bytes[i];
        const rate = view.getUint16(i + slotBytes), length = view.getUint16(i + slotBytes + 2);
        const audioChannels = stereo && channel ? bytes[i + slotBytes + 4] : 1;
        if (channel > cards.length || (audioChannels !== 1 && audioChannels !== 2) ||
            length > 4096 * audioChannels || length % (2 * audioChannels)) throw new Error("Unexpected audio packet.");
        const firstSample = i + headerSize, end = firstSample + length;
        if (end > bytes.length) break;
        if (channel && (rate === 12000 || rate === 24000 || rate === 48000))
          schedule(cards[channel - 1], rate, audioChannels, bytes.subarray(firstSample, end), stream);
        i = end;
      }
      pending = bytes.slice(i);
    }
    if (active()) throw new Error("Audio stream ended. Press Stop audio, then Start audio to reconnect.");
  } catch (error) {
    if (active()) {
      stream.error = error.message;
      audioStatus(current);
    }
  }
}

function renderBank() {
  if (!bank) return;
  const primaryChanged = resizeBank(primaryCards, group ? group.streams.length : bank.channels.length);
  const secondaryChanged = resizeBank(secondaryCards, bank.secondary?.channels.length ?? 0, true);
  if (primaryChanged || secondaryChanged) arrangeCards();
  syncFobosFrequencyBand();
  const secondaryVisible = fobosBandAvailable();
  pinnedFobos.hidden = !bank.secondary?.fobosFrontend?.bands || !secondaryVisible;
  let visibilityChanged = false;
  for (const row of bank.secondary?.channels ?? []) {
    const card = secondaryCards[row.id - 1];
    if (card.fobosBand && card.el.parentElement !== fobosChannels) fobosChannels.append(card.el);
    if (card.el.hidden === secondaryVisible) {
      card.el.hidden = !secondaryVisible;
      visibilityChanged = true;
    }
    if (!card.busy) syncCard(card, secondaryVisible ? row : {...row, active: false});
  }
  let count;
  if (!group) {
    count = `${bank.channels.filter(row => row.active).length} / ${primaryCards.length} tuned`;
    for (const row of bank.channels) {
      const card = primaryCards[row.id - 1];
      if (!card.busy || card.radio.source) syncCard(card, row);
    }
  } else {
    const streams = group.streams;
    const monitor = group.id === MONITOR_GROUP && Array.isArray(bank.monitor) ? bank.monitor : [];
    const saved = monitor.slice(0, streams.length).filter(row => row.hz != null).length;
    count = `${streams.length} ${streams.length === 1 ? "channel" : "channels"}${saved ? ` · ${saved} saved` : ""}`;
    const source = group.id;
    for (let i = 0; i < streams.length; i++) {
      const card = primaryCards[i];
      if (card.busy && card.radio.source === source) continue;
      const entry = monitor[i];
      const base = {id: i + 1, mode: group.mode, hz: streams[i].hz, active: true, snr: null, updated: null};
      const saved = entry?.hz != null;
      syncCard(card, {...(saved ? entry : base), source, editable: Boolean(entry) && !group.readOnly,
        locked: Boolean(group.readOnly), saved});
    }
  }
  if (bank.secondary && secondaryVisible) {
    const secondTuned = bank.secondary.channels.filter(row => row.active).length;
    count = `${bank.receiverName} ${count} · ${bank.secondary.receiverName} ${secondTuned} / ${secondaryCards.length} tuned`;
  }
  find("channel-count").textContent = count;
  orderChannelRows(primaryChanged || secondaryChanged || visibilityChanged);
  applyMix();
  if (player && visibilityChanged) {
    const stream = player.streams.find(item => item.cards === secondaryCards);
    if (stream) stream.heard = false;
    audioStatus(player);
  }
}

function syncCsvControls() {
  const supported = !group || group.id === MONITOR_GROUP;
  csvExport.disabled = csvBusy || !radioReady || !supported;
  csvImport.disabled = csvExport.disabled || Boolean(group?.readOnly);
  csvExport.title = supported ? "Download saved frequencies, modes, AGC, and passband edges as CSV." :
    "Choose Manual tuners or MONITOR to export saved channels.";
  csvImport.title = !supported ? "Choose Manual tuners or an editable MONITOR source to import channels." :
    group?.readOnly ? "MONITOR is listen-only at this address." :
      "Update the channel slots listed in a CSV file and keep the other slots.";
}

function syncFobosControls() {
  const frontend = bank?.secondary?.fobosFrontend;
  const panel = Boolean(frontend?.bands);
  const available = Boolean(frontend) && fobosBandAvailable();
  const legacyStatus = find("fobos-rf-status");
  find("fobos-preset-control").hidden = fobosApply.hidden = legacyStatus.hidden = !available || panel;
  if (!available) {
    fobosResult.hidden = true;
    fobosBandResult.hidden = true;
    return;
  }
  const select = panel ? fobosBand : fobosSelect;
  const options = JSON.stringify(frontend.bands ?? frontend.presets);
  if (options !== fobosOptions) {
    fobosOptions = options;
    fobosDraft = false;
    select.replaceChildren(new Option(panel ? "Choose band" : "Choose preset", ""));
    for (const [name, center] of Object.entries(frontend.presets)) {
      const option = new Option(panel ? name : `${name} · ${tuningMHz.format(center / 1e6)} MHz`, name);
      // Any frequency has no preset center and belongs before the fixed bands.
      select.add(option, panel && center === null ? 1 : null);
    }
    select.options[0].disabled = true;
  }
  if (!fobosBusy && !fobosDraft) select.value = frontend.selected ?? "";
  select.disabled = !radioReady || fobosBusy || secondaryCards.some(card => card.busy);
  fobosApply.disabled = panel || select.disabled || !select.value;
  const status = panel ? find("fobos-band-status") : legacyStatus;
  const limits = bank.secondary.frequencyLimitsHz;
  const range = limits ? ` · Range ${limits.map(hz => tuningMHz.format(hz / 1e6)).join("–")} MHz` : "";
  const text = frontend.centerHz === null ? "Waiting for Fobos RF status" :
    `Fobos center ${tuningMHz.format(frontend.centerHz / 1e6)} MHz · ${tuningMHz.format(frontend.sampleRate / 1e6)} MS/s${range}`;
  if (status.textContent !== text) status.textContent = text;
}

fobosSelect.addEventListener("change", () => {
  fobosDraft = true;
  fobosResult.hidden = true;
  syncFobosControls();
});

fobosApply.addEventListener("click", () => {
  if (!fobosApply.disabled) void applyFobosPreset(fobosSelect.value);
});

fobosBand.addEventListener("change", () => void applyFobosPreset(fobosBand.value));

async function applyFobosPreset(preset) {
  if (!preset || fobosBusy || !radioReady || secondaryCards.some(card => card.busy)) return;
  const feedback = bank.secondary.fobosFrontend.bands ? fobosBandResult : fobosResult;
  fobosBusy = true;
  feedback.textContent = "Checking the Fobos center frequency…";
  feedback.hidden = false;
  syncFobosControls();
  renderBank();
  try {
    const response = await fetch("/secondary/api/fobos-preset", {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({preset}),
      signal: AbortSignal.timeout(10000),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    bank.secondary = result;
    fobosDraft = false;
    const rate = tuningMHz.format(result.fobosFrontend.sampleRate / 1e6);
    feedback.textContent = `${preset} applied. Fobos confirmed ${rate} MS/s.`;
    renderTuningRanges();
  } catch (error) {
    feedback.textContent = error.message || "The Fobos preset could not be confirmed.";
  } finally {
    fobosBusy = false;
    syncFobosControls();
    renderBank();
  }
}

async function transferChannelsCsv(file) {
  if (file ? csvImport.disabled : csvExport.disabled) return;
  const source = group?.id || "";
  const query = source ? `?source=${encodeURIComponent(source)}` : "";
  csvBusy = true;
  csvStatus.hidden = true;
  syncCsvControls();
  try {
    const response = await fetch(`/api/channels.csv${query}`, file ?
      {method: "POST", headers: {"Content-Type": "text/csv; charset=utf-8"}, body: file} : {});
    if (!response.ok) {
      const {error} = await response.json();
      throw new Error(error);
    }
    if (file) {
      const result = await response.json();
      bank[source ? "monitor" : "channels"] = result.rows;
      if ((group?.id || "") === source) {
        for (const id of result.imported) {
          const card = primaryCards[id - 1];
          finishRecording(card);
          card.dirty = false;
          card.refreshInputs = true;
          card.pbSpectrum.resetDraft();
          card.agc.edited = false;
        }
        renderBank();
      }
      csvStatus.textContent = `Imported ${result.imported.length} ${result.imported.length === 1 ? "channel" : "channels"}.`;
    } else {
      const link = document.createElement("a");
      const url = URL.createObjectURL(await response.blob());
      link.href = url;
      link.download = source ? "receiver-console-monitor.csv" : "receiver-console-manual.csv";
      link.hidden = true;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
      csvStatus.textContent = "CSV download started.";
    }
    csvStatus.removeAttribute("data-error");
  } catch (problem) {
    csvStatus.textContent = problem.message || "The channel CSV could not be transferred.";
    csvStatus.setAttribute("data-error", "");
  } finally {
    csvBusy = false;
    csvStatus.hidden = false;
    syncCsvControls();
  }
}

function updateSources() {
  const source = find("group-source");
  const options = JSON.stringify(bank.groups.map(({id, name, readOnly}) => [id, name, readOnly]));
  if (options !== groupOptions) {
    source.replaceChildren(new Option("Manual tuners", ""),
      ...bank.groups.map(item => new Option(item.readOnly ? `${item.name} (Listen only)` : item.name, item.id)));
    source.value = bank.groups.some(item => item.id === preferredSource) ? preferredSource : "";
    groupOptions = options;
  }
  group = bank.groups.find(item => item.id === source.value) || null;
  const nextKey = group ? JSON.stringify(group) : `manual/${bank.channels.length}`;
  if (nextKey !== sourceKey) {
    channels.scrollTop = 0;
    for (const card of primaryCards) {
      finishRecording(card);
      resetChannelAudio(card);
      card.decoder.stop();
      card.dirty = false;
      card.refreshInputs = true;
      card.el.querySelector(".channel-error").hidden = true;
    }
    if (player) reconnectPrimaryAudio(player);
  }
  sourceKey = nextKey;
  syncCsvControls();
  const description = find("group-description");
  description.textContent = group?.readOnly ? "Listen only. Choose Manual tuners for Tune and Release." :
    group?.id === MONITOR_GROUP && Array.isArray(bank.monitor) ?
    "Tune & save remembers this channel on the console. Default restores the radiod setting." :
    group ? group.multicast : "Enter a frequency and mode, then press Tune.";
  description.title = group?.readOnly ? `Tuning and channel names are locked for ${group.name}. Audio source ${group.multicast}.` :
    group ? "Tuning instructions or the multicast audio address for this group." :
      "Manual tuning changes the shared receiver. Release stops receiving on that slot.";
}

function renderTuningRanges() {
  const label = find("tuning-ranges");
  const ranges = [bank, bank.secondary].filter(radio => radio?.frequencyLimitsHz).map(radio => {
    const [low, high] = radio.frequencyLimitsHz.map(hz => tuningMHz.format(hz / 1e6));
    return `${radio.receiverName || radio.radio} ${low}–${high} MHz`;
  });
  const text = ranges.length ? `Tuning ranges · ${ranges.join(" · ")}` : "";
  if (label.textContent !== text) label.textContent = text;
  label.hidden = !ranges.length;
}

function renderWanStatus(active) {
  if (!wanStatus) return;
  wanStatus.hidden = typeof active !== "boolean";
  if (wanStatus.hidden) return;
  const label = active ? "WAN User Active" : "WAN Idle";
  if (wanStatus.textContent !== label) wanStatus.textContent = label;
  wanStatus.toggleAttribute("data-active", active);
}

async function refresh() {
  try {
    const secondary = bank?.secondary;
    const response = await fetch("/api/status", {signal: AbortSignal.timeout(4000)});
    if (!response.ok) throw new Error("Dashboard is unavailable.");
    const data = await response.json();
    // A status request can return while a band change is pending or after it has finished.
    if (fobosBusy || bank?.secondary !== secondary) data.secondary = bank.secondary;
    bank = data;
    radioReady = true;
    demo = data.demo;
    document.body.classList.add("connected");
    find("connection").textContent = data.demo ? "Preview · no radio audio" :
      [data.radio, fobosBandAvailable() ? data.secondary?.radio : null,
        data.lanMonitor ? "MONITOR tuning" : ""].filter(Boolean).join(" · ");
    find("receiver-status").title = data.demo ? "The preview has no live radio audio." :
      data.lanMonitor ? "This address can tune and save MONITOR channels." : "Connected receiver.";
    renderWanStatus(data.wanUserActive);
    find("speaker").disabled = demo;
    renderTuningRanges();
    syncFobosControls();
    updateSources();
    renderBank();
    for (const card of cards) void refreshNotchBand(card);
  } catch {
    radioReady = false;
    syncCsvControls();
    syncFobosControls();
    document.body.classList.remove("connected");
    find("connection").textContent = "Console disconnected";
    find("receiver-status").title = "Waiting to reconnect to the receiver console.";
    renderWanStatus();
    for (const card of cards) if (card.radio) syncCard(card, card.radio);
  } finally {
    setTimeout(refresh, 1300);
  }
}

find("group-source").addEventListener("change", event => {
  if (!bank) return;
  preferredSource = event.target.value;
  try { localStorage.setItem(SOURCE_SETTING, preferredSource); } catch {}
  updateSources();
  renderBank();
});
channelRows.addEventListener("change", () => {
  try { localStorage.setItem(CHANNEL_ROWS_SETTING, channelRows.value); } catch {}
  observeChannelWindow();
});
channelSort?.addEventListener("change", () => {
  try { localStorage.setItem(CHANNEL_SORT_SETTING, channelSort.value); } catch {}
  orderChannelRows();
  channels.scrollTop = 0;
});
csvExport.addEventListener("click", () => void transferChannelsCsv());
csvImport.addEventListener("click", () => csvInput.click());
csvInput.addEventListener("change", () => {
  const file = csvInput.files[0];
  csvInput.value = "";
  if (file) void transferChannelsCsv(file);
});
if (typeof storage.master === "number") find("master-volume").value = storage.master;
find("master-volume").addEventListener("input", () => { applyMix(); saveMix(); });
const muteAllButton = find("mute-all");
muteAllButton.addEventListener("click", () => {
  muteAll = !muteAll;
  muteAllButton.textContent = muteAll ? "Unmute all" : "Mute all";
  muteAllButton.toggleAttribute("data-muted", muteAll);
  muteAllButton.title = muteAll ? "Restore speaker audio with your individual channel settings." :
    "Mute all speaker audio while keeping your channel settings.";
  applyMix();
});
find("clear-solo").addEventListener("click", () => {
  for (const card of cards) { card.mix.solo = false; readouts(card); }
  applyMix();
});
find("speaker").addEventListener("click", () => {
  if (player) stopAudio();
  else void startAudio().catch(error => stopAudio(error.message));
});
setInterval(() => {
  for (const card of cards) {
    updateAudioMeter(card);
    if (!player || !card.radio?.active) continue;
    if (card.mix.sq) updateSquelchStatus(card, card.radio.mode);
    if (card.mix.nb && card.nbPanel.matches(":popover-open"))
      card.repairCount.textContent = `${card.dsp?.repaired || 0} impulses repaired`;
  }
}, 160);
document.addEventListener("visibilitychange", () => {
  for (const card of cards) {
    card.spectrum.sync();
    card.pbSpectrum.sync();
  }
});
window.addEventListener("pagehide", () => {
  for (const card of cards) {
    card.decoder.stop();
    card.spectrum.stop();
    card.pbSpectrum.stop();
    clearNotchBand(card);
  }
  if (player) stopAudio();
});
applyMix();
void refresh();

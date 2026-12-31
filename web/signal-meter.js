"use strict";

// Analog scales and pivot geometry adapted from ka9q-web's html/smeter.js (GPL-3.0).
const S9_POWER = -73;
const DBUV_OFFSET = 90 + 10 * Math.log10(50);
const meterVolts = dbm => 10 ** ((dbm + DBUV_OFFSET) / 20);
const meterTicks = (min, count = 7) =>
  Array.from({length: count}, (_, index) => [min + 20 * index, String(min + 20 * index)]);
const SIGNAL_METER_SCALES = {
  "s-meter": {
    unit: "S", value: Number,
    position: dbm => 0.5 + (dbm - S9_POWER) / (dbm < S9_POWER ? 96 : 120),
    ticks: [[-121, "S1"], [-109, "S3"], [-97, "S5"], [-85, "S7"], [-73, "S9"],
      [-53, "+20"], [-33, "+40"], [-13, "+60"]],
    format: dbm => dbm > S9_POWER ? `S9+${dbm - S9_POWER}` : `S${Math.max(0, 9 + Math.round((dbm - S9_POWER) / 6))}`,
  },
  dbm: {
    unit: "dBm", value: Number, position: dbm => (dbm + 130) / 120, ticks: meterTicks(-130),
    format: dbm => `${dbm} dBm`,
  },
  uv: {
    unit: "µV", value: meterVolts,
    position: uv => uv <= 50 ? uv / 100 : 0.5 + Math.log10(uv / 50) / 6,
    ticks: [[0, "0"], [10, "10"], [20, "20"], [30, "30"], [40, "40"], [50, "50"],
      [500, "500"], [5000, "5k"], [50000, "50k"]],
    format: uv => `${Number(uv.toPrecision(3))} µV`,
  },
  dbuv: {
    unit: "dBµV", value: dbm => dbm + DBUV_OFFSET, position: dbuv => (dbuv + 20) / 120,
    ticks: meterTicks(-20), format: dbuv => `${dbuv.toFixed(1)} dBµV`,
  },
  snr: {unit: "dBm", position: dbm => (dbm + 150) / 140, ticks: meterTicks(-150, 8)},
};

function meterPosition(scale, value) {
  return Math.max(0, Math.min(1, scale.position(value)));
}

function meterPoint(position, radius) {
  return [120 - radius * Math.cos(Math.PI * position), 108 - radius * Math.sin(Math.PI * position)];
}

function meterSvg(tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text !== undefined) node.textContent = text.replace("-", "−");
  return node;
}

function meterArc(face, scale, radius, className, direction = 1, highAt = null) {
  const [left] = meterPoint(0, radius);
  const [right] = meterPoint(1, radius);
  face.append(meterSvg("path", {class: className, d: `M${left} 108 A${radius} ${radius} 0 0 1 ${right} 108`}));
  if (highAt !== null) {
    const [x, y] = meterPoint(highAt, radius);
    face.append(meterSvg("path", {class: "signal-meter-high", d: `M${x} ${y} A${radius} ${radius} 0 0 1 ${right} 108`}));
  }
  for (const [value, label] of scale.ticks) {
    const position = meterPosition(scale, value);
    const [x1, y1] = meterPoint(position, radius);
    const [x2, y2] = meterPoint(position, radius + 6 * direction);
    const [x, y] = meterPoint(position, radius + 15 * direction);
    const color = highAt !== null && position >= highAt ? "signal-meter-high" : className;
    face.append(meterSvg("line", {class: color, x1, y1, x2, y2}),
      meterSvg("text", {class: className, x, y}, label));
  }
}

class SignalMeter {
  constructor(section, savedScale, saveScale) {
    this.section = section;
    this.select = section.querySelector(".signal-meter-type");
    this.face = section.querySelector(".signal-meter-scale");
    this.needle = section.querySelector(".signal-meter-needle");
    this.noiseNeedle = section.querySelector(".signal-meter-needle.signal-meter-noise");
    this.readout = section.querySelector(".signal-meter-value");
    if (Object.hasOwn(SIGNAL_METER_SCALES, savedScale)) this.select.value = savedScale;
    this.select.addEventListener("change", () => {
      saveScale(this.select.value);
      this.drawScale();
      this.draw();
    });
    this.drawScale();
  }

  drawScale() {
    const type = this.select.value;
    const scale = SIGNAL_METER_SCALES[type];
    this.face.replaceChildren();
    if (type === "snr") {
      meterArc(this.face, scale, 86, "signal-meter-high");
      meterArc(this.face, scale, 72, "signal-meter-noise", -1);
    } else {
      meterArc(this.face, scale, 83, "", 1, meterPosition(scale, scale.value(S9_POWER)));
    }
    this.face.append(meterSvg("text", {x: 120, y: 82}, scale.unit));
  }

  update(levels, notice) {
    if (levels !== this.levels) {
      if (Number.isFinite(levels?.noiseDbm)) {
        const power = 10 ** (levels.powerDbm / 10);
        const noise = 10 ** (levels.noiseDbm / 10);
        const now = performance.now();
        if (Number.isFinite(this.lastUpdate)) {
          const weight = 1 - Math.exp(-(now - this.lastUpdate) / 400);
          this.power += weight * (power - this.power);
          this.noise += weight * (noise - this.noise);
        } else {
          this.power = power;
          this.noise = noise;
        }
        this.lastUpdate = now;
      } else {
        this.lastUpdate = null;
      }
      this.levels = levels;
    }
    this.notice = notice;
    if (this.section.open) this.draw();
  }

  setNeedle(needle, scale, value, radius) {
    const visible = Number.isFinite(value);
    needle.toggleAttribute("hidden", !visible);
    if (!visible) return;
    const angle = meterPosition(scale, value) * 180 - 90;
    needle.setAttribute("y2", 108 - radius);
    needle.setAttribute("transform", `rotate(${angle} 120 108)`);
  }

  draw() {
    const type = this.select.value;
    const scale = SIGNAL_METER_SCALES[type];
    const dbm = this.levels?.powerDbm;
    const snrScale = type === "snr";
    let reading = this.notice || "Waiting for RF power…";
    let signal = Number.isFinite(dbm) && !snrScale ? scale.value(type === "s-meter" ? Math.round(dbm) : dbm) : null;
    let noise = null;
    if (Number.isFinite(signal)) {
      reading = scale.format(type === "dbm" ? Math.round(signal) : signal);
    } else if (snrScale && Number.isFinite(this.lastUpdate)) {
      const difference = this.power - this.noise;
      noise = 10 * Math.log10(this.noise);
      const signalDbm = 10 * Math.log10(difference);
      signal = difference > 0 ? Math.max(noise - 1, signalDbm) : noise - 1;
      const snr = difference > 0 ? `${(signalDbm - noise).toFixed(1)} dB SNR` : "Below noise";
      reading = `${snr} · Noise ${noise.toFixed(1)} dBm`;
    } else if (snrScale && Number.isFinite(dbm)) {
      reading = "Noise data unavailable.";
    }
    this.setNeedle(this.needle, scale, signal, snrScale ? 86 : 83);
    this.needle.classList.toggle("signal-meter-high", snrScale);
    this.setNeedle(this.noiseNeedle, scale, noise, 72);
    this.readout.value = reading.replaceAll("-", "−");
  }
}

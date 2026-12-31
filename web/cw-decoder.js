(() => {
  'use strict';

  // International Morse code, ITU-R M.1677-1.
  const morse = new Map(Object.entries({
    '.-':'A', '-...':'B', '-.-.':'C', '-..':'D', '.':'E', '..-.':'F', '--.':'G',
    '....':'H', '..':'I', '.---':'J', '-.-':'K', '.-..':'L', '--':'M', '-.':'N',
    '---':'O', '.--.':'P', '--.-':'Q', '.-.':'R', '...':'S', '-':'T', '..-':'U',
    '...-':'V', '.--':'W', '-..-':'X', '-.--':'Y', '--..':'Z', '..-..':'É',
    '-----':'0', '.----':'1', '..---':'2', '...--':'3', '....-':'4',
    '.....':'5', '-....':'6', '--...':'7', '---..':'8', '----.':'9',
    '.-.-.-':'.', '--..--':',', '---...':':', '..--..':'?', '.----.':"'",
    '-....-':'-', '-..-.':'/', '-.--.':'(', '-.--.-':')', '.-..-.':'"',
    '-...-':'=', '.-.-.':'+', '.--.-.':'@'
  }));
  const defaultDit = .060;
  const shortestDit = .025;
  const longestDit = .200;

  class MorseTiming {
    constructor(emit) {
      this.emit = emit;
      this.reset();
    }

    reset() {
      this.dit = null;
      this.startup = [];
      this.markCount = 0;
      this.keyDown = false;
      this.edge = 0;
      this.symbol = '';
      this.wordBreak = false;
    }

    update(keyDown, now) {
      const duration = now - this.edge;
      if (keyDown !== this.keyDown) {
        if (this.keyDown || this.markCount) {
          this.segment(this.keyDown, duration);
        }
        this.keyDown = keyDown;
        this.edge = now;
      } else if (!keyDown && this.markCount) {
        if (!this.dit && duration >= 1.15) this.calibrate();
        if (this.dit) this.gap(duration);
      }
    }

    segment(mark, seconds) {
      if (mark) this.markCount++;
      if (this.dit) {
        this.decode(mark, seconds);
        return;
      }
      this.startup.push({mark, seconds});
      // Short marks alone can be either dots or dashes at startup. A mix of
      // lengths and the intervening spaces normally resolves that ambiguity.
      if (this.markCount >= 4) this.calibrate();
    }

    calibrate() {
      const marks = this.startup.filter(({mark}) => mark);
      const candidates = marks.flatMap(({seconds}) => [seconds, seconds / 3]);
      const observations = this.startup.filter(({seconds}) => seconds >= .020 && seconds <= 1.4);
      let best = defaultDit;
      let bestCost = Infinity;
      for (const dit of candidates) {
        if (dit < shortestDit || dit > longestDit) continue;
        let cost = .08 * Math.log(dit / defaultDit) ** 2;
        for (const {mark, seconds} of observations) {
          const ratios = mark ? [1, 3] : [1, 3, 7];
          const error = Math.min(...ratios.map(ratio => Math.log(seconds / (dit * ratio)) ** 2));
          cost += Math.min(error, .65);
        }
        if (cost < bestCost) {
          best = dit;
          bestCost = cost;
        }
      }
      this.dit = best;
      for (const {mark, seconds} of this.startup) this.decode(mark, seconds);
      this.startup.length = 0;
    }

    decode(mark, seconds) {
      if (!mark) {
        this.gap(seconds);
        // Estimating from short spaces as well as marks offsets detector edge bias.
        if (seconds >= Math.max(shortestDit, .55 * this.dit) &&
            seconds <= Math.min(longestDit, 1.45 * this.dit)) {
          this.dit += (seconds - this.dit) * .12;
        }
        return;
      }
      const units = seconds / this.dit;
      if (units < .42) return;
      if (units > 5 || this.symbol.length === 7) {
        this.symbol = '';
        return;
      }
      const dash = units >= 1.9;
      this.symbol += dash ? '-' : '.';
      const estimate = seconds / (dash ? 3 : 1);
      if (estimate >= shortestDit && estimate <= longestDit) this.dit += (estimate - this.dit) * .14;
    }

    gap(seconds) {
      if (seconds >= 2.4 * this.dit && this.symbol) {
        this.emit((this.wordBreak ? ' ' : '') + (morse.get(this.symbol) || '?'));
        this.symbol = '';
        this.wordBreak = false;
      }
      if (seconds >= 5.4 * this.dit) this.wordBreak = true;
    }
  }

  class ToneWindow {
    constructor(size, rate) {
      this.rate = rate;
      this.values = new Float64Array(size);
      this.weights = this.values.map((_, i) => .5 - .5 * Math.cos(2 * Math.PI * i / (size - 1)));
      this.weightSum = this.weights.reduce((sum, weight) => sum + weight, 0);
    }

    read(ring, end) {
      this.energy = 0;
      let index = (end - this.values.length + ring.length) % ring.length;
      for (let i = 0; i < this.values.length; i++) {
        const sample = ring[index] * this.weights[i];
        this.values[i] = sample;
        this.energy += sample * sample;
        if (++index === ring.length) index = 0;
      }
    }

    power(hz) {
      const coefficient = 2 * Math.cos(2 * Math.PI * hz / this.rate);
      let last = 0;
      let previous = 0;
      for (const sample of this.values) {
        const current = sample + coefficient * last - previous;
        previous = last;
        last = current;
      }
      return Math.max(0, last * last + previous * previous - coefficient * last * previous);
    }

    amplitude(power) { return 2 * Math.sqrt(power) / this.weightSum; }
    purity(power) { return this.energy ? 2 * power / (this.energy * this.values.length) : 0; }
  }

  class CWDecoder {
    constructor(sampleRate, channels, nominalPitch, autoPitch, emit) {
      // Average over each group of samples before decimating the audio for the tone detector.
      const analysisRate = Math.max(4000, (nominalPitch + 120) * 2.3);
      this.decimation = Math.max(1, Math.floor(sampleRate / analysisRate));
      this.rate = sampleRate / this.decimation;
      this.channels = channels;
      this.nominalPitch = nominalPitch;
      this.autoPitch = autoPitch;
      this.carrierPitch = null;
      this.timing = new MorseTiming(emit);
      this.slow = new ToneWindow(Math.round(this.rate * .050), this.rate);
      this.fast = new ToneWindow(Math.round(this.rate * .020), this.rate);
      this.hop = Math.round(this.rate * .005);
      this.ring = new Float64Array(Math.ceil((this.slow.values.length + this.fast.values.length) / this.hop) * this.hop);
      this.sampleCount = 0;
      this.sampleSum = 0;
      this.groupSize = 0;
      this.level = 0;
      this.keySince = 0;
      this.carrierSeen = 0;
      this.previousCandidate = null;
      this.stableFrames = 0;
      this.probes = Array.from({length: 21}, (_, i) => nominalPitch + (i - 10) * 12);
      this.probes = this.probes.filter(hz => hz >= 60 && hz < this.rate * .45);
    }

    get wpm() { return this.timing.dit ? Math.round(1.2 / this.timing.dit) : null; }
    get pitch() { return this.autoPitch ? this.carrierPitch : this.nominalPitch; }

    feed(samples) {
      for (let i = 0; i < samples.length; i += this.channels) {
        let mono = 0;
        for (let ch = 0; ch < this.channels; ch++) mono += samples[i + ch];
        this.addInput(mono / this.channels);
      }
    }

    silence(frames) {
      for (let i = 0; i < frames; i++) this.addInput(0);
    }

    addInput(sample) {
      this.sampleSum += sample;
      if (++this.groupSize < this.decimation) return;
      this.ring[this.sampleCount % this.ring.length] = this.sampleSum / this.decimation;
      this.sampleCount++;
      this.sampleSum = 0;
      this.groupSize = 0;
      if (this.sampleCount % this.hop === 0) this.analyze();
    }

    analyze() {
      const end = this.sampleCount;
      const slowHop = end % (this.hop * 2) === 0;
      if (this.carrierPitch === null && slowHop && this.acquire(end) && this.autoPitch) {
        // Replay the onset before the slower pitch detector was confident.
        const replay = Math.floor(this.slow.values.length / this.hop) * this.hop;
        for (let at = Math.max(this.hop, end - replay); at < end; at += this.hop) this.detect(at);
      }
      if (this.pitch !== null) this.detect(end);
      if (this.carrierPitch !== null) {
        if (this.autoPitch && this.timing.keyDown) this.carrierSeen = end;
        if (slowHop && (!this.autoPitch || (this.timing.keyDown && end - this.keySince >= this.slow.values.length))) {
          this.track(end);
        }
        if (end - this.carrierSeen > this.rate * 2.4) {
          this.carrierPitch = this.previousCandidate = null;
          this.stableFrames = 0;
        }
      }
    }

    acquire(end) {
      this.slow.read(this.ring, end);
      const powers = this.probes.map(hz => this.slow.power(hz));
      const strongest = powers.indexOf(Math.max(...powers));
      const power = powers[strongest];
      if (this.slow.amplitude(power) < .00015 || this.slow.purity(power) < .25) {
        this.previousCandidate = null;
        this.stableFrames = 0;
        return false;
      }
      const hz = this.probes[strongest] + this.peakOffset(powers[strongest - 1], power, powers[strongest + 1], 12);
      this.stableFrames = this.previousCandidate !== null && Math.abs(hz - this.previousCandidate) <= 14
        ? this.stableFrames + 1 : 1;
      this.previousCandidate = hz;
      if (this.stableFrames < 3) return false;
      this.carrierPitch = hz;
      this.carrierSeen = end;
      return true;
    }

    peakOffset(left, center, right, step) {
      const curvature = 2 * center - left - right;
      if (!(curvature > 0)) return 0;
      return step * Math.max(-1, Math.min(1, .5 * (right - left) / curvature));
    }

    detect(end) {
      this.fast.read(this.ring, end);
      const power = this.fast.power(this.pitch);
      const amplitude = this.fast.amplitude(power);
      const down = this.timing.keyDown;
      const key = amplitude >= Math.max(.0001, this.level * (down ? .26 : .35)) &&
        this.fast.purity(power) >= (down ? .09 : .16);
      this.level = Math.max(key ? amplitude : 0, this.level * .996);
      if (key && !down) this.keySince = end;
      this.timing.update(key, end / this.rate);
    }

    track(end) {
      this.slow.read(this.ring, end);
      const center = this.slow.power(this.carrierPitch);
      if (this.slow.amplitude(center) < .00015 || this.slow.purity(center) < .30) return;
      this.carrierSeen = end;
      const step = 15;
      const left = this.slow.power(this.carrierPitch - step);
      const right = this.slow.power(this.carrierPitch + step);
      const offset = this.peakOffset(left, center, right, step);
      this.carrierPitch = Math.max(this.nominalPitch - 120, Math.min(this.nominalPitch + 120, this.carrierPitch + .15 * offset));
    }
  }

  if (typeof module === 'object') module.exports = {CWDecoder};
  if (typeof window === 'object') window.CWDecoder = CWDecoder;
})();

const assert = require("node:assert/strict");
const test = require("node:test");
const {CWDecoder} = require("../web/cw-decoder.js");

test("the ka9q-web CW decoder tracks a tone above the nominal pitch and decodes it", () => {
  const rate = 12000;
  const dit = rate * 0.06;
  const pitch = 575;
  let output = "";
  const decoder = new CWDecoder(rate, 1, 500, true, text => { output += text; });
  for (const [wordIndex, word] of ["-.-.", "--.-"].entries()) {
    decoder.silence((wordIndex ? 3 : 4) * dit);
    for (const [index, mark] of [...word].entries()) {
      if (index) decoder.silence(dit);
      const samples = new Float32Array(dit * (mark === "." ? 1 : 3));
      for (let i = 0; i < samples.length; i++) {
        const ramp = Math.min(1, i / (rate * 0.003), (samples.length - i) / (rate * 0.003));
        samples[i] = 0.12 * ramp * Math.sin(2 * Math.PI * pitch * i / rate);
      }
      decoder.feed(samples);
    }
  }
  decoder.silence(rate * 1.3);
  assert.equal(output.trim(), "CQ");
  assert.ok(Math.abs(decoder.pitch - pitch) < 8);
});

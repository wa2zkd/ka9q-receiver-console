const assert = require("node:assert/strict");
const test = require("node:test");
const PcmRecording = require("../web/pcm-recorder.js");

test("writes the received sample rate and bit-exact PCM into a mono WAV", async () => {
  const started = new Date("2026-12-29T14:27:15.000Z");
  const samples = Buffer.from([0, 128, 1, 0, 255, 127, 255, 255]);
  for (const rate of [12000, 24000, 48000]) {
    const recording = new PcmRecording(8912125, "usb", 3, started);
    const packets = [Buffer.alloc(65532, 0x5a), Buffer.from(samples)];
    const expected = Buffer.concat(packets);
    assert.equal(recording.wav(), null);
    assert.equal(recording.append(rate, packets[0]), true);
    assert.equal(recording.append(rate, packets[1]), true);
    packets[1].fill(0); // Incoming buffers can be reused.
    const wav = recording.wav();
    const file = Buffer.from(await wav.arrayBuffer());
    assert.equal(recording.filename, "2026-12-29T14_27_15Z_8912.125kHz_usb_ch3.wav");
    assert.equal(wav.type, "audio/wav");
    assert.equal(file.subarray(0, 4).toString(), "RIFF");
    assert.equal(file.readUInt32LE(4), file.length - 8);
    assert.equal(file.subarray(8, 16).toString(), "WAVEfmt ");
    assert.equal(file.readUInt16LE(20), 1);
    assert.equal(file.readUInt16LE(22), 1);
    assert.equal(file.readUInt32LE(24), rate);
    assert.equal(file.readUInt32LE(28), rate * 2);
    assert.equal(file.readUInt16LE(32), 2);
    assert.equal(file.readUInt16LE(34), 16);
    assert.equal(file.subarray(36, 40).toString(), "data");
    assert.equal(file.readUInt32LE(40), expected.length);
    assert.deepEqual(file.subarray(44), expected);
  }
});

test("keeps channel recordings independent and rejects a mixed-rate WAV", async () => {
  const first = new PcmRecording(9000000, "am", 1);
  const second = new PcmRecording(9000000, "am", 2);
  first.append(12000, Uint8Array.of(1, 2));
  second.append(48000, Uint8Array.of(3, 4));
  assert.equal(first.append(24000, Uint8Array.of(5, 6)), false);

  const oldRate = Buffer.from(await first.wav().arrayBuffer());
  const otherChannel = Buffer.from(await second.wav().arrayBuffer());
  assert.equal(oldRate.readUInt32LE(24), 12000);
  assert.equal(otherChannel.readUInt32LE(24), 48000);
  assert.deepEqual([...oldRate.subarray(44)], [1, 2]);
  assert.deepEqual([...otherChannel.subarray(44)], [3, 4]);
});

test("preserves interleaved stereo samples and WAV channel metadata", async () => {
  const recording = new PcmRecording(105900000, "wfm", 1);
  const pcm = Buffer.from([1, 0, 3, 0, 255, 255, 253, 255]);
  assert.equal(recording.append(48000, pcm, 2), true);
  assert.equal(recording.append(48000, pcm, 1), false);
  const file = Buffer.from(await recording.wav().arrayBuffer());
  assert.equal(file.readUInt16LE(22), 2);
  assert.equal(file.readUInt32LE(28), 192000);
  assert.equal(file.readUInt16LE(32), 4);
  assert.deepEqual(file.subarray(44), pcm);
});

/* Stream the ka9q-web RADE V2 receiver over stdin and stdout. */
#include "decoder.h"

#include <math.h>
#include <stdio.h>

enum { INPUT_RATE = 8000, MAX_INPUT_SAMPLES = 2047 };

static bool write_speech(void *context, const int16_t *samples, size_t count)
{
    (void)context;
    const char digits[] = "0123456789abcdef";
    char line[4 * RADE_SPEECH_FRAME_SAMPLES + 4] = "A ";
    if (count > RADE_SPEECH_FRAME_SAMPLES)
        return false;
    for (size_t i = 0; i < count; i++) {
        const uint16_t sample = (uint16_t)samples[i];
        line[2 + 4 * i] = digits[(sample >> 4) & 15];
        line[3 + 4 * i] = digits[sample & 15];
        line[4 + 4 * i] = digits[sample >> 12];
        line[5 + 4 * i] = digits[(sample >> 8) & 15];
    }
    line[2 + 4 * count] = '\n';
    line[3 + 4 * count] = '\0';
    return fputs(line, stdout) >= 0;
}

int main(void)
{
    setvbuf(stdout, NULL, _IOLBF, 0);
    struct decoder receiver = {0};
    if (!decoder_open(&receiver, write_speech, NULL)) {
        fputs("Could not initialize the FreeDV RADE V2 decoder.\n", stderr);
        decoder_close(&receiver);
        return 1;
    }

    unsigned char header[2];
    unsigned char pcm[MAX_INPUT_SAMPLES * 2];
    float samples[MAX_INPUT_SAMPLES];
    unsigned updates = 0;
    bool ok = true;
    while (fread(header, sizeof header, 1, stdin) == 1) {
        const size_t count = ((header[0] & 0x7f) << 8) | header[1];
        const bool reset = (header[0] & 0x80) != 0;
        if (!count || count > MAX_INPUT_SAMPLES || fread(pcm, 2, count, stdin) != count ||
            (reset && !decoder_reset(&receiver))) {
            ok = false;
            break;
        }
        for (size_t i = 0; i < count; i++) {
            const int value = pcm[2 * i] | (pcm[2 * i + 1] << 8);
            samples[i] = (value < 32768 ? value : value - 65536) / 32768.0f;
        }
        ok = decoder_feed(&receiver, INPUT_RATE, samples, count, false);
        if (!ok)
            break;
        if (updates++ % 10 == 0) {
            const float snr = isfinite(receiver.snr) ? receiver.snr : 0;
            const float offset = isfinite(receiver.offset) ? receiver.offset : 0;
            if (printf("S %d %.2f %.2f\n", receiver.sync, snr, offset) < 0)
                break;
        }
    }
    decoder_close(&receiver);
    return ok && !ferror(stdin) && !ferror(stdout) ? 0 : 1;
}

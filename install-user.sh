#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")"
target="$HOME/.local/share/ka9q-receiver-console"
units="$HOME/.config/systemd/user"
umask 077
rade_cache="${FREEDV_BUILD_DIR:-${KA9Q_WEB_DIR:-$HOME/ka9q-web}/.freedv-build}"
build=
if [ -r "$rade_cache/built" ]; then
    licenses="$rade_cache/licenses"
    if [ ! -r "$licenses/RADE-C-LICENSE" ] || [ ! -r "$licenses/Opus-COPYING" ]; then
        printf 'Missing FreeDV license notices in %s\n' "$licenses" >&2
        exit 1
    fi
    build=$(mktemp -d)
    trap 'rm -rf -- "$build"' EXIT
    make freedv FREEDV_BUILD_DIR="$rade_cache" FREEDV_OUTPUT="$build/freedv-receive"
elif [ -n "${FREEDV_BUILD_DIR:-}${KA9Q_WEB_DIR:-}" ]; then
    printf 'A completed ka9q-web FreeDV build is required at %s\n' "$rade_cache" >&2
    exit 1
else
    printf 'FreeDV: ka9q-web build cache not found at %s. Any existing helper will be kept.\n' "$rade_cache"
fi

install -d "$target/web" "$units"
install -m 0644 console.py decoders.py groups.py spectrum.py wan_access.py "$target/"
install -m 0644 web/index.html web/console.js web/dsp.js web/notch-spectrum.js web/pcm-recorder.js \
    web/cw-decoder.js web/decoder-panel.js web/signal-meter.js web/console.css "$target/web/"
if [ -n "$build" ]; then
    install -d "$target/licenses"
    install -m 0644 "$licenses/RADE-C-LICENSE" "$licenses/Opus-COPYING" "$target/licenses/"
    install -m 0755 "$build/freedv-receive" "$target/"
fi
install -m 0644 receiver-console.service "$units/ka9q-receiver-console.service"
if [ ! -e "$target/config.json" ]; then
    install -m 0600 config.example.json "$target/config.json"
fi
systemctl --user daemon-reload
systemctl --user enable ka9q-receiver-console.service
systemctl --user restart ka9q-receiver-console.service

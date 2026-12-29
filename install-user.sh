#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")"
target="$HOME/.local/share/ka9q-receiver-console"
units="$HOME/.config/systemd/user"
umask 077
install -d "$target/web" "$units"
install -m 0644 console.py groups.py spectrum.py "$target/"
install -m 0644 web/index.html web/console.js web/dsp.js web/notch-spectrum.js web/pcm-recorder.js web/console.css "$target/web/"
install -m 0644 receiver-console.service "$units/ka9q-receiver-console.service"
if [ ! -e "$target/config.json" ]; then
    install -m 0600 config.example.json "$target/config.json"
fi
systemctl --user daemon-reload
systemctl --user enable ka9q-receiver-console.service
systemctl --user restart ka9q-receiver-console.service

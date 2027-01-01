# KA9Q Receiver Console

A browser receiver and stereo mixer for ka9q-radio. The channel bank follows the selected radiod source and displays every channel in that group. The console runs on the same Linux host as radiod and uses its existing control and audio multicast groups.

## Use it

Open `http://localhost:8089` on the receiver or use its LAN address after enabling LAN access. In **Source**, choose **Manual tuners** to set any channel's frequency in kHz and select USB, LSB, AM, SAM, CW-U, CW-L, or NFM. Press **Tune** for each channel you want. Tune requests are confirmed by radiod. The initial frequencies are editable examples.

On a phone, turn the screen sideways to open the console. Where the browser supports orientation locking, **Open in landscape** switches to fullscreen landscape.

Choose a named **Source** to see and listen to every channel in that radiod group. Use **Rows** to choose how many channels the scrollable list shows at once. The browser remembers the setting and starts at four rows. Short screens may fit fewer rows, and the other channels remain reachable by scrolling. The console opens **MONITOR** by default when available. Use **Sort** to show channels in slot order, alphabetically by name, or with tuned channels first and names alphabetized within each group. The browser remembers the sort setting.

In **MONITOR**, edit a channel's frequency or mode and press **Tune & save**. The console saves the change by channel number on the receiver and retunes it automatically after a restart. A saved channel uses its own receive stream in the console. Press **Default** to return that channel to its configured radiod frequency and mode. To tune freely while listening to another named group, choose **Manual tuners**.

Use the **Name** box beside the SNR reading to add a label of up to 10 characters. Press Enter or click away to save. Clear the box to remove the name. Names are shared across browsers and saved on the receiver for each source and channel number.

Press **Start audio** in your listening browser. **Mute**, **Solo**, **Volume**, and **Pan** are per slot. Master volume controls the whole stereo mix. **Mute all** silences playback until you press it again and keeps the individual channel settings. **Release** immediately removes a manual tuner from the mix and lets the short radio lease expire. Frequency and mode presets are saved on the receiver. Playback settings are saved in each browser.

Each channel has left and right audio peak meters that follow its volume and pan controls. A centered mono channel shows the same level on both bars.

The channel volume slider has marks at 25% intervals. The pan bar is solid at center and fades toward the quieter side as you move the slider.

Press **SQ** (squelch), **NB** (noise blanker), or **NF** (notch filter) to open its settings and use the **Enabled** checkbox. The button letters are green when active and gray when off. **SQ** is amber while waiting or muted and blue in FM monitor bypass. **NF** is amber when an RF notch is on standby. **More** is green when a custom passband is active. AM, SAM, USB, and LSB have HYBRID, VOICE, and SNR squelch plus audio noise blanking. NFM on manual tuners uses radio SNR for squelch and offers a monitor bypass. Linked PCM-only FM groups lack SNR, so their browser gate passes audio through. USB, LSB, CW-U, and CW-L support an audio-frequency notch with adjustable center frequency and width. All three processors start off, and their settings are saved per channel in the browser.

The **NF** panel shows live RF power from 5 kHz below to 5 kHz above the tuned frequency. Click either side to lock the notch to that RF frequency. The notch is active inside the confirmed receive passband and stays on standby outside it, including after a retune. Move the audio-frequency slider to clear the RF lock and set the notch by audio pitch. The plot is requested while the panel is open.

In NFM, open **SQ → CTCSS high-pass** to reduce CTCSS (PL) tones in that channel’s speaker audio. The filter works with squelch on or off. Raw PCM recordings retain the incoming audio.

Press **More** to open the floating channel settings panel. On a tuned manual or editable saved MONITOR channel, use **Passband (PB)** to drag either edge, click the plot to move the nearest edge, or type the lower and upper offsets in Hz. The current passband is shaded in green and pending edges appear in blue. Press **Apply** to save the change or **Restore original** to return to the radiod mode’s edges. The plot covers ±5 kHz, or ±10 kHz in NFM. Custom edges are shared and remain with the slot until you restore them or change the receive mode. Protected and linked channels have read-only passbands.

In **AGC**, the **SLOW**, **MED**, and **FAST** buttons show their hang time and recovery rate. Press a preset to apply it immediately. Presets keep the channel’s headroom and threshold. **MANUAL** lets you set AGC on/off, gain when off, headroom, threshold, hang time, and recovery rate. Press **Apply manual settings** to send and save those entries. AGC is available in AM, SAM, USB, LSB, CW-U, and CW-L on tuned manual and editable saved MONITOR channels.

AGC settings are shared and saved per slot. Manual tuners reapply them on **Tune**, including after a console restart. Saved MONITOR channels restore them automatically after a restart. **Default** clears a MONITOR slot’s saved tuning and AGC settings.

Use **More → Sample rate** to set a channel’s radiod audio output to 12, 24, or 48 kHz. **Mode default** uses 24 kHz for NFM, 48 kHz for WFM, and 12 kHz for the other modes. The selection is saved per manual or editable MONITOR slot. Changes apply immediately on a live channel and on the next **Tune** for a standby tuner. Switching to NFM clears a 12 kHz selection. **Default** clears the saved MONITOR sample rate along with the tuning.

After **Start audio**, choose **More → Record PCM** on an active channel, including a listen-only channel. Choose **Stop & save WAV** to download a 16-bit PCM file at the received sample rate. Manual broadcast WFM records both audio channels. If radiod falls back to mono, the same signal is recorded on both sides. The recording takes the console’s incoming samples before browser squelch, blanking, notch, mute, pan, or volume. If the tuning, source, sample rate, or audio connection changes, save the finished file under **Recordings ready to save** before leaving the page.

Open **More → Meter** for the ka9q-web analog RF dial. It shows the selected channel’s received power with browser audio on or off. Choose dBm, S-units, µV, dBµV, or SNR. The SNR dial shows signal in red and noise in blue. The scale is saved in the browser for that channel. An RF reading requires radiod status for the tuned channel.

### Decoders

Open **More → Decoders** on a channel. Select the same decoder again to stop it. CW and HFDL offer **Save Text**, **Copy**, and **Clear**. Native decoders have separate receive streams that follow the tuned frequency without changing the channel’s listening mode, passband, or group permissions.

- **CW** decodes Morse tones from the channel’s audio in USB, LSB, CW-U, and CW-L after **Start audio**. The pitch defaults to the receiver’s shift in CW-U and CW-L and to 500 Hz in USB and LSB. Use **Pitch** for tones farther away. **Auto pitch** follows a nearby tone and shows the estimated speed.
- **HFDL** runs `dumphfdl` on the host and reads a private 12 kHz I/Q stream. It can decode with browser audio stopped.
- **FreeDV** uses the RADE V2 receiver on a private 8 kHz stream that follows the channel’s confirmed USB or LSB mode. Other receive modes use USB for the decoder. The default filter is +800 to +2,200 Hz in USB and −2,200 to −800 Hz in LSB. **Apply edges** adjusts the private filter. Retuning keeps the applied edges, and switching sidebands mirrors them. **Listen** plays decoded speech through the channel’s volume, pan, mute, and solo settings.

See [reusing the installed ka9q-web HFDL and FreeDV engines](INSTALL.md#optional-decoder-engines).

In USB or LSB, **Both sidebands** opens the receive passband to −5 through +5 kHz on a manual tuner or saved MONITOR channel. **Restore passband** reloads the mode’s original edges. Signals at the same audio pitch can overlap when both sides are received, so one notch may attenuate both.

### Listen to two radios

With a [second radiod configured](INSTALL.md#add-a-second-receiver) for a receiver such as a Fobos, the primary radio’s selected source and the second radio’s manual tuners appear in one channel list. The Source toolbar shows the configured tuning range for each radio. Tune a channel on either radio and press **Start audio** once. Volume, pan, mute, solo, and Master Volume apply across the mixer. The **Source** dropdown and channel CSV controls apply to the primary radio. The radios keep separate saved tuner presets.

The [Fubos section](INSTALL.md#fobos-band-bank) sits above the scrolling list when the receiver is connected. Its shared **Band** dropdown covers FM broadcast, NOAA Weather Radio, airband, and the U.S. amateur bands from 6 m through 23 cm. The six channels below it accept frequencies in MHz and can be tuned independently within the selected band. At 50 MS/s, **FM 88–108** covers the full broadcast band in one selection, and **UHF Air 243–283** uses AM with 25 kHz tuning steps. The FM mode control shows **STE** in muted cyan during stereo reception and returns to **WFM** in mono.

Choose **Any frequency** to enter an RF frequency in MHz and choose a mode. Tuning outside the current Fobos range moves the shared center. The Band row shows the resulting tuning range, and channels outside that range go to standby.

Fobos playback and PCM recording continue when you change the primary radio’s **Source**.

### Audio flow

![Flow diagram from RX888 and Fobos RTP streams through PCM to browser playback, including the WAV recording, decoder, and meter branches](docs/audio-flow.svg)

### Import and export channels

Choose **Manual tuners** or **MONITOR**, then use **Export CSV** to download the configured manual slots or saved MONITOR overrides. The CSV includes the frequency in kHz, mode, AGC profile and values, and any custom lower and upper passband offsets in Hz. Blank AGC and passband fields use the radiod mode defaults.

Use **Import CSV** to update the numbered slots in the selected source. Start with an export or create a UTF-8 CSV with `channel`, `frequency_khz`, and `mode` columns. Unlisted slots keep their settings. Idle manual slots use the imported settings on the next **Tune**. Active manual slots and saved MONITOR slots apply them as radiod confirms tuning. A listen-only MONITOR source allows export. Use the LAN tuning address for import when LAN-only tuning is enabled.

## Add a group

Set `radiod_config` to the path of your active radiod configuration file to load its groups. The console reads named sections that contain frequencies and publish signed 16-bit PCM at 12, 24, or 48 ksps. It checks for changes while the browser is open. When your new radiod section is running, choose it in **Source**. Use a distinct multicast group name, specify the mode and sample rate, and provide a `freq` list. A group with TTL 0 works on this same host.

To point to a compatible group defined elsewhere, add an entry to `groups` in `~/.local/share/ka9q-receiver-console/config.json` and restart the console service. Supply the stream's actual SSRC if it differs from its rounded frequency in kHz.

```json
{
  "name": "My group",
  "multicast": "my-group.local",
  "mode": "usb",
  "rate": 12000,
  "encoding": "s16be",
  "channels": 1,
  "streams": [{"hz": 8912000, "ssrc": 8912}]
}
```

Addresses belong to groups set up on this receiver. Set `interface` to the appropriate IPv4 interface address for multicast originating outside the local loopback interface.

## Protect a group

Set `"read_only_groups": ["radio:HFDL"]` in `~/.local/share/ka9q-receiver-console/config.json` and restart the console service. Use `radio:` followed by the exact radiod section name, or `extra:` followed by the exact name of a group defined in the console config. Add `"radio:MONITOR"` to lock its current settings, including saved overrides. The list is optional.

Linked groups such as HFDL already use the frequencies and modes configured in radiod. The read-only setting also protects shared channel names and blocks changes to tuning, defaults, receive passband, and sample rate wherever the console provides those controls. Every listener can still play audio, use the spectrum and audio processors, and adjust their own mix. The lock applies to requests made through the console.

Use [LAN-only MONITOR tuning](INSTALL.md#let-lan-users-edit-monitor) to give the LAN a separate tuning address and keep MONITOR read-only at the address you share.

## Install and troubleshoot

See [INSTALL.md](INSTALL.md) for LAN and WAN setup, port forwarding, and read-only group configuration.

The service uses Python 3.9 or newer, systemd, and [ka9q-radio](https://github.com/ka9q/ka9q-radio)'s `tune` executable. Run `sh ./install-user.sh` as your normal Linux user. This puts `config.json` in `~/.local/share/ka9q-receiver-console/` and preserves any existing settings.

Set `radio` to your radiod status group and `tune` to the path of the executable. The console uses `audio_group` for its own loopback PCM streams. Change the example address if it is in use on your host. To enable LAN access, set `bind` to `0.0.0.0` and add your actual `HOST:PORT` to `allowed_hosts`, for example `radio.example:8089`. Keep the HTTP console on a trusted LAN. Frequency tuning is shared across browsers. Restart the console after editing its settings.

```sh
systemctl --user restart ka9q-receiver-console
systemctl --user status ka9q-receiver-console --no-pager
journalctl --user -u ka9q-receiver-console -n 30 --no-pager
```

To preview the interface locally without a radio, run `python3 console.py --demo --config config.example.json` from the repository and open `http://localhost:8089`.

## License

The console is distributed under [GPL version 3](LICENSE). The voice squelch, noise blanker, and notch filter were adapted from [ka9q-web](https://github.com/wa2n-code/ka9q-web). PCM recording follows [WA2N’s raw WAV recorder](https://github.com/wa2n-code/ka9q-web/commit/94550a537bcf92a4ff2f38e91e9a77906818bca5). The CW detector, HFDL input, and FreeDV RADE receiver follow the [ka9q-web development decoders](https://github.com/wa2n-code/ka9q-web/tree/2eacfbda90d323838673ed36113494eea002fe05).

# Install KA9Q Receiver Console

## Install on the receiver

Install the console alongside an existing ka9q-web installation on the Linux host running radiod. The console needs Python 3.9 or newer, systemd user services, and the [ka9q-radio](https://github.com/ka9q/ka9q-radio) `tune` executable. For HFDL and FreeDV it reuses the [existing decoder components](#optional-decoder-engines) from ka9q-web.

Run these commands as the Linux account that will run the console.

```sh
git clone https://github.com/wa2zkd/ka9q-receiver-console.git
cd ka9q-receiver-console
sh ./install-user.sh
nano ~/.local/share/ka9q-receiver-console/config.json
```

Set `radio` to your radiod status multicast group and `tune` to the full path to the executable. To load named groups such as HFDL and MONITOR, set `radiod_config` to the active radiod configuration file. For PCM sources defined in the console itself, see [Add a group](README.md#add-a-group).

The installer enables and starts `ka9q-receiver-console.service` for this user. Running it from a newer checkout replaces the application files and preserves an existing `config.json`. After editing the settings, restart the service as the same user.

```sh
systemctl --user restart ka9q-receiver-console.service
systemctl --user status ka9q-receiver-console.service --no-pager
```

Open `http://localhost:8089/` on the receiver to confirm the default local connection.

## Add a second receiver

Set a display name for the primary receiver and add a `secondary_receiver` object in the existing console configuration. This example uses a Fobos radiod on the same host, centered at 100 MHz. Set the frequency limits to the band's usable range for your radio and keep the second PCM multicast group distinct from the primary `audio_group`.

```json
{
  "receiver_name": "RX888",
  "secondary_receiver": {
    "receiver_name": "Fobos",
    "radio": "fobos.local",
    "audio_group": "239.255.0.18",
    "frequency_limits_hz": [96350000, 103650000],
    "default_frequency_hz": 100000000,
    "modes": ["nfm", "wfm", "am", "usb", "lsb", "cwu", "cwl", "sam"]
  }
}
```

Restart the console. The Fobos manual tuners appear alongside the primary list. The console asks radiod for a separate PCM stream for each tuned slot, including 48 kHz mono PCM for wide FM. The second radio's presets are saved in a separate file beside the primary channel bank. Tune only within the frequencies covered by that radiod instance.

## Access from the LAN

1. Give the receiver a stable LAN IPv4 address, for example through a DHCP reservation in the router.
2. Edit the existing `config.json` and set the following keys. Replace `192.168.1.50` with your receiver's address and keep the other settings in the file.

   ```json
   {
     "bind": "0.0.0.0",
     "port": 8089,
     "allowed_hosts": ["localhost:8089", "127.0.0.1:8089", "192.168.1.50:8089"]
   }
   ```

3. If the receiver has a firewall, allow inbound TCP port `8089` from the trusted LAN. Restart the user service.
4. Open `http://192.168.1.50:8089/` from a second device on the LAN. If you prefer a local DNS name, add its exact name and port to `allowed_hosts` as well.

`allowed_hosts` lists the address and port the browser uses to reach the console. Entries contain just the hostname or IP and the port, without a URL scheme or path. The console accepts plain HTTP and has no login. Listeners who can reach it can change shared settings on editable channels.

## Access from outside the LAN

For private remote access, use a VPN that can reach the receiver. Connect to the VPN and open the LAN URL above. If you use a separate VPN address for the receiver, add that address and port to `allowed_hosts` and allow the VPN traffic in the receiver's firewall.

### Direct IPv4 port forwarding

Direct forwarding exposes the console over plain HTTP to anyone the router allows through. Even with HFDL and MONITOR locked, visitors can still use Manual tuners. Use the VPN option when you want access limited to authorized listeners.

1. Verify LAN access first. The router needs a public IPv4 address that accepts inbound connections. If the router's WAN address belongs to an upstream router you control, forward through that router too. If your ISP uses carrier-grade NAT, ask for a public IPv4 address or use a VPN that works behind carrier-grade NAT. The range `100.64.0.0/10` is commonly used for ISP-side shared addressing. [RFC 6598](https://www.rfc-editor.org/rfc/rfc6598.html)
2. Choose the public hostname or IP address visitors will use. For a changing public IP, use a DNS name that updates with it. This example uses `receiver.example.net` and external port `18089`.
3. In the router, forward **external TCP 18089** to **192.168.1.50 TCP 8089**. The browser audio and spectra use the same HTTP port. Keep the radio's multicast ports on the LAN. [Router port-forwarding example](https://www.tp-link.com/us/support/faq/1379/)
4. Add the public hostname and **external** port to `allowed_hosts`, keeping the existing LAN entries. The router forwards traffic to port `8089`, and the browser uses `receiver.example.net:18089` in its request.

   ```json
   {
     "allowed_hosts": [
       "localhost:8089",
       "127.0.0.1:8089",
       "192.168.1.50:8089",
       "receiver.example.net:18089"
     ]
   }
   ```

5. Restart the console. Open `http://receiver.example.net:18089/` from outside your LAN, for example on a phone with Wi-Fi turned off. This also avoids relying on whether your router supports reaching its public address from inside the LAN.

## Make HFDL or another group read-only

Add `read_only_groups` to the existing `config.json`. The example supplied with a new installation already includes HFDL. Existing installations keep their previous configuration and may need this key added.

```json
{
  "read_only_groups": ["radio:HFDL"]
}
```

| Group | ID to add to `read_only_groups` |
| --- | --- |
| Radiod section `[HFDL]` | `radio:HFDL` |
| Radiod section `[MONITOR]` | `radio:MONITOR` |
| Radiod section `[Utility]` | `radio:Utility` |
| Entry named `My group` in the console's `groups` list | `extra:My group` |

Use the exact section or group name, including case. To list the IDs the running console sees, run this on the receiver with the default local address.

```sh
curl -fsS http://127.0.0.1:8089/api/status |
  python3 -c 'import json, sys; print("\n".join(group["id"] for group in json.load(sys.stdin)["groups"]))'
```

Restart the service and choose the group marked **(Listen only)** under **Source**. The console rejects attempts to change the group's shared channel names, frequencies, modes, passbands, or sample rates. When you lock MONITOR, its saved overrides stay in effect and the server also blocks reset and CSV import requests. Listeners can still play audio and use the mixer, spectrum, and audio filters.

The server enforces the lock for all visitors. Manual tuners are separate from named groups and remain editable.

### Let LAN users edit MONITOR

To keep MONITOR read-only at the main console address while allowing edits on the LAN, add `monitor_lan` to `config.json`. Use the receiver's LAN address with its network prefix and choose a TCP port separate from the main console. Keep `radio:HFDL` in `read_only_groups` if you want HFDL locked at both addresses. Remove `radio:MONITOR` from that list if you want LAN edits.

```json
{
  "monitor_lan": {
    "interface": "192.168.1.50/24",
    "port": 8090
  }
}
```

Restart the console and open `http://192.168.1.50:8090/` from that LAN. The console shows **LAN tuning**, and MONITOR offers **Tune & save**. The main address on port `8089` continues to play the same MONITOR channels and shows **Read-only**. Allow TCP `8090` from the LAN subnet in the receiver's firewall if needed, and keep router forwarding pointed at the main console port.

## Troubleshoot access

- **403 Forbidden when opening the console** usually means the URL's hostname and port are missing from `allowed_hosts`. For WAN access, use the public hostname and external port.
- **Connection refused or timed out** points to the service, its listening address, the firewall, or the router. Test from the receiver, then on the LAN, then from cellular data or another outside connection.
- **The group is missing.** Check that the console can read the active `radiod_config` and that the feed meets [the group requirements](README.md#add-a-group).

```sh
journalctl --user -u ka9q-receiver-console.service -n 30 --no-pager
```

## Optional decoder engines

CW decoding is included in the browser and works with any receive mode. HFDL and FreeDV run on the Receiver Console host and use short-lived private radiod channels.

- For **HFDL**, the console uses ka9q-web’s `KA9Q_HFDL_DECODER` path from `/etc/radio/ka9q-web-status.conf`, or the one set in the console service’s environment. If neither defines the path, the console looks for `dumphfdl` on its PATH. Set `hfdl_decoder` in the console’s `config.json` to override the executable or wrapper, or set it to `null` to disable HFDL for the console.
- For **FreeDV**, keep the build cache from a ka9q-web installation built with FreeDV. The installer looks in `~/ka9q-web/.freedv-build` and uses the existing RADE and Opus libraries to compile the console’s helper. It needs a C compiler, Make, and libsamplerate development files to link that helper. For a different ka9q-web checkout, run `KA9Q_WEB_DIR=/path/to/ka9q-web sh ./install-user.sh`. For a separate build cache, use `FREEDV_BUILD_DIR=/path/to/.freedv-build sh ./install-user.sh`. If a package install has no build cache, use the cache from a compatible ka9q-web source build or set `freedv_decoder` to an existing Receiver Console helper.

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

Restart the console. The Fobos manual tuners appear alongside the primary list. The console asks radiod for a separate PCM stream for each tuned slot. Manual WFM channels in the 88–108 MHz broadcast band use 48 kHz stereo when radiod detects a stereo pilot, with mono playback otherwise. The second radio's presets are saved in a separate file beside the primary channel bank. Tune only within the frequencies covered by that radiod instance.

### Fobos band bank

To use six channels with a shared Band dropdown, set `"fobos_band_tuner": true` inside `secondary_receiver`, remove any `fobos_presets` entry, and restart the console. Set `samprate = 20000000` or `samprate = 50000000` in the Fobos radiod configuration for its tunable RF input, and restart that radiod instance. Include `am`, `nfm`, and `wfm` in the receiver's modes.

The **Band** dropdown offers U.S. FM broadcast, NOAA Weather Radio, VHF airband, and the 6 m, 2 m, 1.25 m, 70 cm, 33 cm, and 23 cm amateur bands. Wide bands have sub-bands. Choose a band, set a frequency in MHz, and press **Tune** on any of the six channels. The NWS band offers seven weather frequencies in a dropdown and uses **NFM**. The Air bands use **AM** and accept 25 kHz steps, such as `121.500` or `121.525` MHz. The FM broadcast bands use **WFM** and accept 100 kHz steps, such as `96.5` or `96.6` MHz. Amateur bands offer a mode choice. The Fubos section stays above the scrolling channel list while radiod reports the receiver. Its band is shared by all listeners. Changing bands puts channels that fall outside the new band settings on standby and keeps their saved frequencies and modes. The first six saved slots appear in this panel and any additional slots are kept in the channel bank file.

At 50 MS/s, **FM 88–108** covers the full FM broadcast band for all six channels in one selection. **UHF Air 243–283** uses AM and accepts 25 kHz steps, including 243.000, 255.400, 257.800, and 282.800 MHz. At 20 MS/s, FM broadcast uses the two **FM 88–104** and **FM 92–108** selections.

In **Any frequency**, choose a mode and enter a frequency in MHz. A frequency inside the current range uses the existing RF center. Tuning outside it moves the Fobos RF center and puts channels outside the resulting range on standby. The Band row displays the range that radiod can use at the new center.

### Custom Fobos RF presets

For a Fobos on its tunable RF input, set `samprate = 20000000` or `samprate = 50000000` in the Fobos radiod configuration. Add the following setting inside `secondary_receiver` in the console configuration, then restart the console. Names appear in the **Fobos RF** dropdown and the values are center frequencies in Hz.

```json
"fobos_presets": {
  "FM 88–104": 96000000,
  "FM 92–108": 100000000,
  "Airband 118–134": 126000000
}
```

Choose a preset and select **Apply preset**. The console verifies radiod's live center and hardware sample rate, then shows its updated tuning range. It uses up to 8 MHz on each side of the center at 20 MS/s or up to 20 MHz at 50 MS/s, subject to the radio's reported filter edges. This is separate from each channel's PCM sample rate in **More**.

Use the two FM presets to cover 88–108 MHz across two windows. For 121.5 MHz, apply **Airband 118–134**, enter `121500` kHz on a Fobos channel, and select **AM**.

The Fobos center is shared by all listeners. Signed-in WAN users and LAN users can apply the presets. Tuned Fobos channels outside the new range go to standby and keep their saved settings. Use **Tune** to bring a standby channel back after switching to a window that covers it. If radiod restarts, it uses the startup center specified in its own configuration.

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

`allowed_hosts` lists the address and port the browser uses to reach the console. Entries contain just the hostname or IP and the port, without a URL scheme or path. The LAN console uses plain HTTP without a sign-in. Listeners who can reach it can change shared settings on editable channels.

## Access from outside the LAN

For private remote access, use a VPN that can reach the receiver. Connect to the VPN and open the LAN URL above. If you use a separate VPN address for the receiver, add that address and port to `allowed_hosts` and allow the VPN traffic in the receiver's firewall.

### Password-protected WAN access

Configure a separate HTTPS port for WAN visitors. The regular LAN addresses still open without a password. The HTTPS address requires the username and password for the page, audio, decoders, and controls. The WAN listener uses its own host list and never grants LAN-only MONITOR tuning.

1. Choose a public DNS name that points to your router and obtain a trusted TLS certificate covering that name. Put the certificate chain and its private key on the receiver where the console service account can read them. TLS protects the password in transit. [HTTP Basic authentication and TLS](https://www.rfc-editor.org/rfc/rfc7617.html#section-4)
2. As the console service account, create the local credentials file. Choose a username in place of `listener`. Enter the password when prompted. The file stores a salted password hash and uses permissions `0600`.

   ```sh
   cd ~/.local/share/ka9q-receiver-console
   python3 wan_access.py wan-users.json listener
   ```

3. Add `wan_access` to the existing `config.json`. Use your actual LAN subnet and certificate paths. Relative paths resolve beside `config.json`. The HTTPS port must differ from the existing console ports.

   ```json
   {
     "wan_access": {
       "port": 8443,
       "lan_networks": ["192.168.1.0/24"],
       "allowed_hosts": ["receiver.example.net:8443"],
       "credentials_file": "wan-users.json",
       "certificate": "tls/fullchain.pem",
       "private_key": "tls/privkey.pem"
     }
   }
   ```

   With `wan_access` enabled, the main HTTP listener accepts connections from the configured LAN subnets and localhost. The console checks the connection’s source address directly. Keep HTTP access on the LAN and route public traffic to the HTTPS listener.

4. Restart the console. In the router, forward the public TCP port to TCP `8443` on the receiver and remove any previous public forwards to the console’s HTTP ports. If the external port differs from `8443`, use the external port in `wan_access.allowed_hosts` and in the browser URL. Keep radiod’s multicast ports on the LAN.
5. Test the usual LAN URL and then open `https://receiver.example.net:8443/` from a device outside the LAN. Your browser prompts for the WAN credentials.

To replace the credentials, run the password file command again and restart the console. Restart after replacing or renewing the TLS certificate so the listener loads it. Configure port forwarding only when the router has a reachable public address.

### Use a certificate on a separate Apache server

When Apache already serves the public hostname, it can handle TLS and the password file on a separate HTTPS port. Set the following on the receiver in place of `wan_access`. Use the Apache host's LAN address, your LAN subnet, and the public hostname with its external port.

```json
{
  "wan_proxy": {
    "address": "192.168.1.23",
    "lan_networks": ["192.168.1.0/24"],
    "allowed_hosts": ["receiver.example.net:8443"]
  }
}
```

Restart the receiver console. The public hostname is accepted on the backend only from the Apache host. LAN clients use the regular console addresses. Apache sends the original Host and Origin so the console can check HTTPS control requests.

For trusted WAN listeners, set `"allow_monitor_tuning": true` inside `wan_proxy` to allow the same MONITOR edits as the dedicated LAN tuning address. Apache still requires the WAN login. Groups in `read_only_groups` remain read-only at both addresses.

On the Apache host, create a password file outside the document root with `sudo htpasswd -cB /etc/apache2/receiver-console.htpasswd listener`. Set ownership to `root:www-data` and mode `0640` so Apache can read it. In a new site configuration, use the existing certificate files for the public name.

```apache
Listen 8443 https
<VirtualHost *:8443>
    ServerName receiver.example.net
    SSLEngine on
    SSLCertificateFile /etc/letsencrypt/live/receiver.example.net/fullchain.pem
    SSLCertificateKeyFile /etc/letsencrypt/live/receiver.example.net/privkey.pem

    ProxyRequests Off
    ProxyPreserveHost On
    <Location "/">
        AuthType Basic
        AuthName "KA9Q Receiver Console"
        AuthBasicProvider file
        AuthUserFile /etc/apache2/receiver-console.htpasswd
        Require valid-user
        RequestHeader unset Authorization
    </Location>
    ProxyPass "/" "http://192.168.1.50:8089/"
    ProxyPassReverse "/" "http://192.168.1.50:8089/"
</VirtualHost>
```

Enable Apache's `ssl`, `proxy`, `proxy_http`, `headers`, `auth_basic`, and `authn_file` modules and the new site. Run `sudo apache2ctl configtest` before reloading Apache. Forward the router's public TCP port to port `8443` on **Apache**, and remove any old public forwards to the console's HTTP ports. See the [Apache reverse proxy guide](https://httpd.apache.org/docs/2.4/howto/reverse_proxy.html) and [authentication guide](https://httpd.apache.org/docs/2.4/howto/auth.html).

With either WAN setup, set `"wan_single_listener": true` in the console configuration to allow one WAN browser to stream audio at a time. The same browser can listen to both radios. The slot opens when that browser stops its audio streams and any open FreeDV decoder. Other signed-in WAN browsers can view the console while they wait. LAN audio does not use this slot.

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

Restart the console and open `http://192.168.1.50:8090/` from that LAN. The console shows **MONITOR tuning**, and MONITOR offers **Tune & save**. The main address on port `8089` continues to play the same MONITOR channels and shows **Read-only**. Allow TCP `8090` from the LAN subnet in the receiver's firewall if needed, and forward WAN access only to the HTTPS port.

## Troubleshoot access

- **403 Forbidden** can indicate an unlisted hostname or a request to a LAN-only address from outside the allowed subnet. Use `wan_access.allowed_hosts` for the public hostname and external port.
- **401 Sign-in required** means the WAN listener needs the configured username and password.
- **Connection refused or timed out** points to the service, its listening address, the firewall, or the router. Test from the receiver, then on the LAN, then from cellular data or another outside connection.
- **The group is missing.** Check that the console can read the active `radiod_config` and that the feed meets [the group requirements](README.md#add-a-group).

```sh
journalctl --user -u ka9q-receiver-console.service -n 30 --no-pager
```

## Optional decoder engines

CW decoding is included in the browser and works with any receive mode. HFDL and FreeDV run on the Receiver Console host and use short-lived private radiod channels.

- For **HFDL**, the console uses ka9q-web’s `KA9Q_HFDL_DECODER` path from `/etc/radio/ka9q-web-status.conf`, or the one set in the console service’s environment. If neither defines the path, the console looks for `dumphfdl` on its PATH. Set `hfdl_decoder` in the console’s `config.json` to override the executable or wrapper, or set it to `null` to disable HFDL for the console.
- For **FreeDV**, keep the build cache from a ka9q-web installation built with FreeDV. The installer looks in `~/ka9q-web/.freedv-build` and uses the existing RADE and Opus libraries to compile the console’s helper. It needs a C compiler, Make, and libsamplerate development files to link that helper. For a different ka9q-web checkout, run `KA9Q_WEB_DIR=/path/to/ka9q-web sh ./install-user.sh`. For a separate build cache, use `FREEDV_BUILD_DIR=/path/to/.freedv-build sh ./install-user.sh`. If a package install has no build cache, use the cache from a compatible ka9q-web source build or set `freedv_decoder` to an existing Receiver Console helper.

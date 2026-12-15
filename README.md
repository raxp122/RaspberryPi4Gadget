# RaspberryPi4Gadget

A pocket-sized IT helpdesk tool built from a Raspberry Pi 4 and a 3.5" touch screen.

At its core is **PiLauncher**, a touch launcher written in Python/pygame. It starts at boot, draws straight to the
framebuffer (no desktop environment), reads the touch panel directly, and updates itself from this repository's
GitHub releases. On top of it run the apps: a wired **Network tester** that tells you which switch port a wall socket is
patched to, a **Wi-Fi tester** for signal, channels and roaming problems, **Quick Keyboard** that types BitLocker
recovery keys and other text into a PC over USB-C, **PC diagnostics** that collects a read-only report from a Windows
PC over USB-C, a **Printer tester** that checks a printer or its wall socket and sends test pages, and a
**Settings** app.

> The user interface is in Italian. Screenshots below are rendered from the real launcher code with sample data.

<p align="center">
  <img src="docs/screenshots/home.png" width="420" alt="Home screen">
  <img src="docs/screenshots/nettest.png" width="420" alt="Network tester">
</p>

## Contents
- [Hardware](#hardware)
- [Installation](#installation)
- [The launcher](#the-launcher)
- [Apps](#apps)
  - [Settings](#settings)
  - [Network tester](#network-tester)
  - [Wi-Fi tester](#wi-fi-tester)
  - [History](#history)
  - [Quick Keyboard](#quick-keyboard)
  - [PC diagnostics](#pc-diagnostics)
  - [Printer tester](#printer-tester)
- [Over-the-air updates](#over-the-air-updates)
- [Useful commands](#useful-commands)
- [Repository layout](#repository-layout)
- [Writing an app](#writing-an-app)

## Hardware

| Part | Details |
|---|---|
| Board | Raspberry Pi 4 |
| Screen | Kuman 3.5" SPI HAT, 320×480, ILI9486 controller (DRM driver) |
| Touch | Resistive, ADS7846 / XPT2046 |
| OS | Raspberry Pi OS based on Debian 13 (trixie), booting to console |
| Power | 5 V / 3 A supply or power bank |

### Screen setup
Add these lines at the end of `/boot/firmware/config.txt`, under `[all]`:
```
dtparam=spi=on
dtoverlay=piscreen,drm,speed=16000000,rotate=270
```
With the DRM driver the `rotate` parameter has no effect: the panel stays 320×480 portrait and the launcher rotates
the image itself (Settings → Schermo e touch).

Boot to the console instead of the desktop:
```bash
sudo raspi-config nonint do_boot_behaviour B1
```

## Installation

On the Raspberry Pi, over SSH:
```bash
curl -fsSL https://raw.githubusercontent.com/raxp122/RaspberryPi4Gadget/main/install.sh | bash
```

The installer:
1. installs the required packages (`python3-pygame`, `network-manager`, `bluez`, `fonts-dejavu-core`, `ethtool`,
   `iw`, `ieee-data`, …);
2. downloads the latest release, verifies its SHA-256 checksum and unpacks it into `/opt/pilauncher`;
3. imports the touch calibration and settings from an older install in `~/pilauncher`, if there is one;
4. creates the `pilauncher.service` systemd unit (starts at boot, restarts on failure) and disables the text login
   on tty1. SSH keeps working.

On first start, if no calibration exists, the launcher shows five crosshairs to tap.

To try a branch before it is merged:
```bash
curl -fsSL https://raw.githubusercontent.com/raxp122/RaspberryPi4Gadget/<branch>/install.sh | bash -s -- --branch <branch>
```

## The launcher

- **Home**: a large clock, the date and a grid of apps. Apps are discovered automatically from the `apps/` folder.
- **Status bar**: time, Wi-Fi signal, Bluetooth, CPU temperature, `⚡` when the power supply is too weak and `↑` when
  an update is available. Tapping the status bar always takes you back home.
- **Touch**: raw evdev input with an affine calibration, median filtering, taps and drag-to-scroll lists.
- **Keyboards**: an on-screen keyboard, plus USB and Bluetooth keyboards (Italian layout; Enter confirms,
  Esc goes back).
- **Display**: the launcher draws a 480×320 landscape surface, rotates it and writes only the changed rows to
  `/dev/fb0` in RGB565. The SPI panel manages about 6 full-screen frames per second, so the UI avoids full-screen
  animation.

## Apps

### Settings

<p align="center">
  <img src="docs/screenshots/settings.png" width="420" alt="Settings">
  <img src="docs/screenshots/updates.png" width="420" alt="Updates">
</p>

- **Wi-Fi**: scan, connect (with on-screen password entry), forget networks, show IP address.
- **Bluetooth**: power, scan, pair, connect, remove devices.
- **Schermo e touch** (screen and touch): flip the screen 180°, calibrate the touch panel, change the SPI clock.
- **Data e ora** (date and time): time zone and NTP status.
- **Sistema** (system): host name, IP addresses, temperature, load, memory, disk, uptime, under-voltage warnings.
- **Aggiornamenti** (updates): installed and latest version, release notes, one-tap install (see
  [Over-the-air updates](#over-the-air-updates)).
- **Alimentazione** (power): restart the launcher, reboot, shut down.

### Network tester

Plug a cable into the Pi's Ethernet port and the checks run by themselves, one after another, each with a
green/yellow/red indicator. Tap any row for the full details.

<p align="center">
  <img src="docs/screenshots/nettest.png" width="420" alt="Network tester checks">
  <img src="docs/screenshots/nettest-switch.png" width="420" alt="Switch and port details">
</p>

| Check | What it shows |
|---|---|
| **Cable and link** | Speed, duplex, the switch's maximum speed, CRC errors. Warns when a gigabit link comes up at 100 Mbit/s, which usually means a cable with broken pairs |
| **Switch and port** | Switch name, port, port description, data and voice VLAN, management IP, read from LLDP and CDP announcements (it listens for up to 65 s). Detects ports that require 802.1X. Spanning tree details: protocol, root bridge, path cost, topology changes |
| **IP address** | Address, gateway, DNS, domain, DHCP server, lease and how long DHCP took. Duplicate IP check (ARP probe), every DHCP server that answers (flags rogue servers), DHCP relay, option 82, NTP, TFTP for IP phones (options 66/150), WPAD, the tester's reverse DNS name, IPv6 |
| **Gateway** | Ping latency and loss, gateway MAC and vendor, MTU |
| **DNS** | Resolves an external name and the internal domain on every DNS server, finds the domain controllers (SRV records) and `wpad.<domain>` |
| **Internet** | HTTP and HTTPS reachability (tells open network, proxy/captive portal and blocked network apart), traceroute and MTU |
| **Company servers** | Reachability of servers you enter by hand (TCP ports or ping) and the clock offset against the NTP server |

When DHCP does not answer, the tester runs a **detailed DHCP test**: it sends its own DHCP requests for 12 seconds
and reports any offers, how much traffic reaches the port and whether the link dropped. That separates a dead
port from one that ignores the tester (port security, MAC-bound assignment, NAC/802.1X). It then keeps waiting,
because some corporate ports only hand out an address after one or two minutes.

<p align="center">
  <img src="docs/screenshots/nettest-ip.png" width="420" alt="IP configuration">
  <img src="docs/screenshots/nettest-tools.png" width="420" alt="Tools">
</p>

**IP configuration** (tap the IP row): switch between DHCP and saved static IP profiles (address, mask, gateway, DNS
and a note). Before using a static address the tester checks that no other device has it. *Detect the port's
network* passively listens to ARP traffic for 25 s and suggests the subnet, the gateway, the addresses in use and the
ones that are being looked for but not answering (often the IP of the PC that was unplugged from that socket).

**Tools**:
- **Socket history**: every test with date and time (see [History](#history)).
- **Saved reports**: read them again, show them as a QR code, or share them on a read-only web page.
- **Company servers**: the list of servers to check on every test (see below).
- **Test a site or server** (`name:port`, 443 by default): DNS, TCP and, on encrypted ports, the TLS handshake and
  certificate. It tells apart a firewall that drops the connection, a proxy that closes it during the handshake,
  SSL inspection (certificate issued by the firewall, e.g. Fortinet, Palo Alto, Zscaler), an internal CA the tester
  does not know, an expired certificate and a certificate for the wrong name.
- **PBX (SIP)**: sends three SIP OPTIONS requests over UDP and checks TCP 5060. Any SIP answer means the network is
  fine and a phone that does not register has an account or configuration problem; no answer points to the firewall,
  a missing VPN or a SIP ALG.
- **Expected IPs**: the list of devices with a static IP (POS terminals, printers, tills, controllers), entered by hand
  or imported from an `ip-attesi.csv` file (`ip;name;mac`) copied onto the Quick Keyboard drive. The network scan
  compares it with what answers (see Active scans).
- **Continuous ping** to any address, with a latency graph.
- **Blink the switch port**: turns the link off and on every 1.5 s for 30 s, so the port LED in the network cabinet
  blinks and you can find the right socket.
- **Cable test** (`ethtool --cable-test`): status of the four pairs and distance to a fault, when the network chip
  supports it.
- **Renew DHCP**, **detailed DHCP test**, **resolve a name** on all DNS servers.
- **Active scans** (off until you enable them): devices on the subnet via ARP, with name and vendor, and the open
  ports among 23 common ones on a given address. With a list of expected IPs the device scan shows which expected
  devices are present, missing or answering with a different MAC, which devices are not on the list, and the free
  addresses (no answer and not on the list) to use before assigning a static IP. They send traffic to many addresses, so use them only where you
  are allowed to.

<p align="center">
  <img src="docs/screenshots/nettest-qr.png" width="420" alt="Report as QR code">
  <img src="docs/screenshots/nettest-servers.png" width="420" alt="Company servers">
</p>

**Reports for tickets**: the *Report* button asks for the socket or office name (pre-filled from the switch port
description) and saves a plain-text report with everything collected. From there you can:
- show a **QR code** with a summary, to scan with your phone and paste into a ticket (split into pages if long);
- turn on **Share via web**, a read-only page on port 8080 with all reports, to open from a PC. It switches itself
  off after 30 minutes and is reachable from every network the Pi is connected to.

The last 200 reports are kept in `/opt/pilauncher/data/reports/`.

<p align="center">
  <img src="docs/screenshots/nettest-scan.png" width="420" alt="Scan compared with expected IPs">
  <img src="docs/screenshots/nettest-tls.png" width="420" alt="TLS test showing SSL inspection">
</p>

**Company servers**: enter name, address (IP or host name) and TCP ports of the servers to check, with the on-screen
or a USB keyboard. Encrypted ports (443, 636, 8443, …) also get the TLS handshake and certificate check described above. The list is stored **only on the Pi** (`/opt/pilauncher/data/config.json`) and never goes to GitHub.

During the automatic checks the tester listens to the switch's service traffic (LLDP, CDP, STP, 802.1X) and only
sends what a normal PC sends: DHCP, an ARP probe for its own address, ping, DNS, connections to the configured
servers and a traceroute. Port blinking and active scans must be started by hand.

### Wi-Fi tester

Uses the Pi's own Wi-Fi radio (2.4 and 5 GHz) and the `iw` command, which gives far more detail than NetworkManager.

<p align="center">
  <img src="docs/screenshots/wifitest.png" width="420" alt="Wi-Fi tester">
  <img src="docs/screenshots/wifitest-aps.png" width="420" alt="Access points of a network">
</p>

- **Current connection**: network, access point (BSSID and vendor), channel and band, signal in dBm with a rating
  (excellent ≥ -55, good ≥ -67, fair ≥ -75, poor below) and link speed.
- **Visible networks**: every network with its number of access points, bands and security. For each access point:
  signal, channel, channel width, standard (n/ac/ax), connected clients and channel utilisation (when the AP
  advertises them, as enterprise APs usually do), 802.11k/v/r fast-roaming support.
- **Channel usage**: access points per channel at 2.4 and 5 GHz.
- **Connection test**: IP, gateway, DNS and Internet over Wi-Fi.
- **Signal and roaming monitor**: signal every second, gateway ping and access point changes while you walk around.
- **Warnings**: a device stuck on a weak AP while a much stronger one of the same network is available, signal below
  -67 dBm (where voice and video start to suffer), 2.4 GHz-only networks, congested channels, 2.4 GHz APs outside
  channels 1/6/11, obsolete security.
- **Wi-Fi history**: every scan with date and time (see [History](#history)).
- **Report** with QR code, like the network tester.

<p align="center">
  <img src="docs/screenshots/wifitest-channels.png" width="420" alt="Channel usage">
  <img src="docs/screenshots/wifitest-monitor.png" width="420" alt="Signal and roaming monitor">
</p>

The Pi 4 radio does not see 6 GHz (Wi-Fi 6E) networks. If `iw` is missing, the app falls back to NetworkManager
with fewer details.

### History

<p align="center">
  <img src="docs/screenshots/history-net.png" width="420" alt="Socket history">
</p>

Every completed test is recorded automatically, with date and time:
- **Socket history** (Network tester → Strumenti → Storico prese): switch, port, port description, data and voice
  VLAN, switch management IP, 802.1X, IP address, gateway, time to get an address, link speed and the result of every
  check. If the switch announcement (LLDP/CDP) arrives after the checks have finished, the same entry is completed.
- **Wi-Fi history** (Wi-Fi tester → Storico Wi-Fi): network, access point, channel, signal, speed, number of visible
  networks and APs, warnings and the strongest signal of each network.

Both lists can be searched with the on-screen or a USB keyboard (switch name, port, VLAN, IP, network…), and entries
can be deleted one by one or all together. Over time the socket history becomes a map of which socket is patched to
which switch port. It is stored only on the Pi, in `/opt/pilauncher/data/history-net.jsonl` and
`history-wifi.jsonl` (last 2000 entries each).

### Quick Keyboard

<p align="center">
  <img src="docs/screenshots/quickkeys.png" width="420" alt="Quick Keyboard">
  <img src="docs/screenshots/quickkeys-storage.png" width="420" alt="USB drive mode">
</p>
<p align="center">
  <img src="docs/screenshots/quickkeys-keyboard.png" width="420" alt="Keyboard mode">
  <img src="docs/screenshots/quickkeys-type.png" width="420" alt="Typing a file">
</p>

Types text files into a PC as if it were a USB keyboard. Built for BitLocker recovery keys, which otherwise have to be
read and typed by hand, and for setup commands during Windows OOBE.

1. **USB drive mode** (*Chiavetta*): connect the gadget to your own PC with the USB-C cable. The PC sees a small USB
   drive called `TASTIERA`; copy one or more `.txt` files onto it (one BitLocker key or one text per file), eject it
   and unplug the cable. Powered by the PC, the gadget simply switches off.
2. Connect the gadget to the PC that needs the text. It powers up from that PC.
3. **Keyboard mode** (*Tastiera*): the gadget now shows up as a keyboard only (the drive is not exposed to this PC).
   Pick a file, check it and tap **Scrivi**. Tap **Elimina** to delete the file afterwards.

Details:
- **BitLocker keys are recognised automatically** (48 digits in 8 groups) and typed as digits only. The digit keys
  are the same on Italian and US keyboards, and the gadget is a standard "boot protocol" keyboard, so it works in the
  BitLocker pre-boot recovery screen and in the BIOS/UEFI as well as in Windows.
- **Other text** is typed with the chosen keyboard layout of the target PC (**IT** or **US**), because letters and
  symbols sit on different keys. Characters that the layout cannot type are listed and skipped. Optionally the
  gadget presses Enter at the end.
- **Privacy**: previews are masked until you tap *Mostra*; the content never goes into reports or to GitHub. Deleting
  a file also wipes its content from the drive image. *Delete after typing* is recommended for BitLocker keys.
- Text files saved by Notepad in UTF-8 (with or without BOM), UTF-16 or ANSI are all read correctly.

Requirements and limits:
- Only the **USB-C** port of the Pi 4 can act as a device (keyboard or drive); the four USB-A ports are host-only, so
  a USB-A to USB-C cable from those ports to a PC does not work. On first use the app offers to add
  `dtoverlay=dwc2,dr_mode=peripheral` to `config.txt` and reboot. Powering through the USB-C port keeps working.
- When powered by the PC, a laptop USB-C port is usually enough; a USB-A port (500–900 mA) may not be enough for the
  Pi and the screen. A USB-C power/data splitter lets the gadget run from a power bank while the cable carries only
  data. Use **Spegni il gadget** before unplugging when you can.
- Some company PCs block USB drives: in that case the USB drive mode does not show up on your PC, while the keyboard
  mode still works on the target PC.

### PC diagnostics

<p align="center">
  <img src="docs/screenshots/pcdiag.png" width="420" alt="PC diagnostics">
  <img src="docs/screenshots/pcdiag-run.png" width="420" alt="Diagnostics in progress">
</p>
<p align="center">
  <img src="docs/screenshots/pcdiag-done.png" width="420" alt="Log ready">
  <img src="docs/screenshots/pcdiag-log.png" width="420" alt="Log split by step">
</p>

Plug the gadget into a Windows PC and tap **Avvia diagnostica**: it collects a full read-only report of the PC in a
few minutes, without touching the PC's keyboard.

1. The gadget shows up as a **keyboard and a USB drive at the same time** (drive label `PIDIAG`). Before connecting it
   writes the current `diag.ps1` script onto the drive.
2. When Windows has loaded the drivers, the gadget presses **Win+R** and types one short command that finds the
   `PIDIAG` drive and runs the script in PowerShell as the logged-on user. The command uses no AltGr keys, so it types
   the same on Italian and US keyboards (the layout can still be switched).
3. The script runs every check, each with a time limit, and writes `PCNAME_yyyy-mm-dd_hhmm.txt` onto the gadget's
   drive. After every step it presses Scroll Lock: Windows sends the new LED state to every keyboard, so the gadget
   counts the steps and shows the progress and the step in progress.
4. At the end Scroll Lock is restored, the drive is ejected and the screen shows **Log pronto**.

What it collects (**read only**: no `sfc`, `DISM /RestoreHealth`, `chkdsk /f` or other repairs; those are for you to
decide afterwards): summary of PC and user with pending reboot, `systeminfo`, `Get-ComputerInfo`, BIOS and serial
number, BitLocker (`manage-bde -status` plus the Explorer status, which works without admin rights), disks and free
space, memory and top processes, `ipconfig /all`, adapters and network profiles, `netsh wlan show interfaces`,
`route print`, proxy, gateway ping and `Test-NetConnection` (Internet, HTTPS), DNS servers and `nslookup` (also the
domain controllers' SRV record), `nltest /dsgetdc:` and `dsregcmd /status`, `gpresult /r`, `Get-HotFix`, critical
and error events of the last 7 days plus unexpected shutdowns and blue screens of the last 30, devices with problems,
automatic services that are not running, antivirus and firewall, printers, time sync, battery health and
`powercfg /batteryreport` (saved next to the log as an `.html` file).

Admin rights are not needed: commands that require them (for example `manage-bde`) record "access denied" in the log
and the script moves on. A command that hangs is stopped after its time limit.

Getting the log out:
- **On the gadget**: *Log salvati* lists the logs; each one is split by step, with steps that timed out, failed or
  needed admin rights marked.
- **Web page**: *Condividi via web* serves the logs on port 8080 for 30 minutes, with a *scarica* (download) link for
  each, handy from a phone to upload the file to a chat or a ticket.
- **USB drive**: *Chiavetta per il tuo PC* shows the `PIDIAG` drive to your own PC, to copy (or delete) the logs.

Notes: the script can also be run by hand from the drive (`powershell -EP Bypass -File E:\diag.ps1`). Stay off the
PC's keyboard and mouse while the gadget types the command. If nothing happens (Run dialog blocked by policy, drive
not ready yet), tap **Scrivi di nuovo**. Same USB-C requirements as Quick Keyboard.

### Printer tester

<p align="center">
  <img src="docs/screenshots/printtest-direct.png" width="420" alt="Cable plugged into the printer">
  <img src="docs/screenshots/printtest-state.png" width="420" alt="Printer status">
</p>
<p align="center">
  <img src="docs/screenshots/printtest-jack.png" width="420" alt="Printer wall socket">
  <img src="docs/screenshots/printtest-listen.png" width="420" alt="Listening on the printer ports">
</p>

Two ways to connect the gadget:

**Cable plugged into the printer** (*Cavo collegato alla stampante*). No switch, no DHCP server: the gadget finds the
printer by listening to what it sends (ARP, IP traffic, DHCP requests, mDNS announcements, LLDP), then takes a free
temporary address in the same subnet and checks:
- ping and the printing ports: 9100 (RAW), 631 (IPP), 515 (LPD), 80/443 (web page);
- status over SNMP (read-only `public` community) and IPP: model, name, location, serial number, page count, display
  message, errors (paper, toner, door, jam…) and supply levels.

*Stampa di prova* sends a test page with date, printer IP and the method used: plain text wrapped in PJL/PCL on port
9100, a one-page PDF over IPP, a text page over LPD (queue name configurable) or a ZPL label for Zebra-compatible label
printers. If the printer is set to DHCP and only sends requests, *Dai un IP alla stampante* answers them with a
temporary address (`192.168.250.10`): the small DHCP server replies only to the MAC address found on the cable. The
IP address can also be typed in by hand, read from the printer's configuration page.

**Cable in the printer's wall socket** (*Cavo nella presa della stampante*). Runs the network tester checks (link,
switch, port and VLAN, IP, gateway, DNS), then:
- *Stampante*: the printer IP, subnet and gateway (saved on the Pi, with a list of recent printers). If the printer
  answers, its ports and status are checked from the socket and ports with no answer are reported as probably
  filtered by a firewall or ACL. If the printer is unplugged and its address is free, the gadget says whether the
  socket is in the printer's subnet; if the socket is in another subnet, it points to a wrong VLAN.
- *Print server*: name or IP, ping and ports 445 (SMB), 135 (RPC), 9100, 631.
- *Usa l'IP della stampante sul tester* (printer unplugged only): the gadget takes the printer IP and gateway, so the
  checks run exactly as the printer would see them. If the gateway does not answer, the socket is in another VLAN or
  the switch port accepts only the printer's MAC (port security / NAC).
- *Ascolta le porte*: with the printer IP, the gadget answers on 9100, 631, 515, 80 and SNMP and shows who connects
  (the print server is recognised), print jobs with size and language (PCL, PostScript, PDF, ZPL…) and ARP requests
  for the address. From the print server run `Test-NetConnection <ip> -Port 9100` or send a job to the queue: if
  it shows up, the path from the server to the socket works. Received jobs are discarded, not printed.

The temporary address uses a separate NetworkManager profile (`pilauncher-print`) that never starts on its own: leaving
the app restores the usual configuration. Results go to the reports (text, QR code, web page) and to the printer
history (`history-print.jsonl`).

## Over-the-air updates

```
push to main ──► GitHub Action "Release" ──► release vX.Y.N ──► the Pi sees it ──► tap Install
```

- **Automatic releases**: every push to `main` that changes `pilauncher/` creates a release with
  `pilauncher-vX.Y.N.tar.gz` and its `.sha256` ([`release.yml`](.github/workflows/release.yml)). `X.Y` comes from
  [`pilauncher/VERSION`](pilauncher/VERSION); `N` increases by itself.
- **Checking**: the launcher asks GitHub for the latest release at start-up and every 6 hours.
- **Installing**: by hand, from Settings → Aggiornamenti → Installa. The package is downloaded, checked, compiled,
  unpacked into a new folder and activated by switching a symbolic link; then the launcher restarts.
- **Automatic rollback**: if the new version does not stay up for 30 seconds and gets restarted more than 3 times,
  [`guard.sh`](pilauncher/guard.sh) switches back to the previous version and reports it on the updates screen.

Layout on the Pi:
```
/opt/pilauncher/
├── current -> releases/v1.0.3   version in use
├── releases/                    current and previous version
├── data/                        config.json, calib.json, reports/, history-*.jsonl,
│                                quickkeys.img (kept across updates)
└── guard.sh                     run by systemd before every start
```

Updates replace only the launcher code. New system packages added to `install.sh` reach a Pi only when the
installer is run again, so the code keeps working without them.

## Useful commands

| What | Command |
|---|---|
| Live log | `journalctl -u pilauncher -f` |
| Restart the launcher | `sudo systemctl restart pilauncher` |
| Stop the launcher | `sudo systemctl stop pilauncher` |
| Installed version | `readlink /opt/pilauncher/current` |
| Recalibrate over SSH | `sudo systemctl stop pilauncher && sudo PILAUNCHER_DATA=/opt/pilauncher/data python3 /opt/pilauncher/current/main.py --calibrate` |
| Uninstall | `sudo systemctl disable --now pilauncher && sudo systemctl enable --now getty@tty1` |

## Repository layout

```
install.sh                  installer (latest release or a branch)
.github/workflows/          automatic releases
tools/screenshots.py        regenerates the README screenshots
docs/screenshots/           README images
pilauncher/
├── main.py                 main loop
├── VERSION                 version series (e.g. 1.0)
├── guard.sh                automatic rollback
├── core/
│   ├── display.py          rotation and partial writes to /dev/fb0
│   ├── touch.py            evdev input, calibration, gestures
│   ├── calibrate.py        5-point calibration
│   ├── framework.py        screens, navigation, status bar, dialogs, background tasks
│   ├── ui.py               theme, fonts, vector icons, Button, Toggle, ListView
│   ├── keyboard.py         on-screen keyboard
│   ├── usbkbd.py           USB/Bluetooth keyboards (Italian layout)
│   ├── system.py           Wi-Fi, Bluetooth, date/time, system info, power
│   ├── updater.py          over-the-air updates
│   ├── netdiag.py          wired diagnostics (link, LLDP/CDP/STP, 802.1X, DHCP, ARP, ping, DNS, TCP, NTP, HTTP)
│   ├── wifidiag.py         Wi-Fi diagnostics (iw scan, link, analysis)
│   ├── qr.py               dependency-free QR code generator
│   ├── webshare.py         read-only web page for reports
│   ├── history.py          local test history
│   ├── usbgadget.py        USB-C device mode (configfs): USB drive, keyboard or both
│   ├── hidkeys.py          text to keyboard reports, Italian and US layouts
│   ├── fatdisk.py          FAT disk image: format, list, read, write and wipe files
│   ├── printdiag.py        printers: SNMP, IPP, test pages (RAW, IPP, LPD, ZPL), discovery, mini DHCP, port listener
│   └── home.py             home screen and app discovery
└── apps/
    ├── settings.py         Settings
    ├── nettest/            Network tester (checks, IP config, tools, reports, servers, active scans, history)
    ├── wifitest/           Wi-Fi tester
    ├── quickkeys/          Quick Keyboard
    ├── pcdiag/             PC diagnostics (script.py = the PowerShell script and its steps)
    └── printtest/          Printer tester
```

## Writing an app

Any module or package in `pilauncher/apps/` that defines an `APP` dictionary shows up on the home screen:
```python
from core.framework import Screen
from core.ui import text, icon_info

class Hello(Screen):
    title = "Hello"

    def draw_content(self, s):
        text(s, "Hello!", self.body.center, 24, anchor="center")

APP = {"name": "Hello", "icon": icon_info, "color": (40, 120, 200), "order": 10, "screen": Hello}
```

Things to know:
- The logical surface is 480×320. `self.body` is the area below the status bar and the header.
- The screen is redrawn only when `mgr.dirty` is true. Touches set it automatically; for animations set it yourself.
- Prefer small updates to full-screen animation: the SPI panel does about 6 full frames per second.
- Run slow work (network, system commands) with `self.mgr.run(function, on_done, "Message…")`, which runs it in a
  thread and shows a progress indicator.
- `self.mgr.toast("…")` shows a notice, `self.mgr.confirm(...)` a confirmation dialog.
- Physical keyboards arrive in `on_key(kind, value)`, with `kind` either `"char"` or `"key"`.

Development flow: work on a branch, try it on the Pi with `install.sh --branch`, then merge to `main`. The merge
creates a release and every Pi gets it as an update.

To refresh the screenshots after changing the UI:
```bash
python3 tools/screenshots.py
```

## License

See [LICENSE](LICENSE).

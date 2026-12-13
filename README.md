# Notering

Notering is a peer-to-peer notes app. It includes a compact dark desktop GUI, a keyboard-driven TUI, and a touch-friendly Android interface. Notes are stored locally in SQLite, use ISO 8601 UTC timestamps, and sync directly over TCP. UI text uses a monospace font.

## Platforms

- **Linux:** `dist/Notering` is the one-file executable built for x86_64 Linux. Its GTK 4 desktop GUI runs natively on Wayland and on X11; `--tui` opens the terminal interface. GTK 4 runtime libraries are required.
- **Windows:** download the `Notering-Windows-x64` artifact from the latest successful [Actions build](https://github.com/zmata535-dev/Notering/actions). It contains `Notering.exe`.
- **Android:** download `Notering-Android-APK` from the latest successful [Actions build](https://github.com/zmata535-dev/Notering/actions) and install the APK. Android allows local network access while Notering is open.

The Windows and Android builds are produced by GitHub Actions on pushes to `main`, version tags, or manual workflow runs.

## Run from Python

Python 3.10 or newer is required for desktop and terminal use. Linux uses GTK 4 for the GUI, Windows uses Tkinter, and the terminal interface uses curses.

```sh
python3 notering.py
python3 notering.py --tui
```

On Linux, the desktop GUI uses GTK 4 through PyGObject. Install GTK 4 and PyGObject from your distribution packages before running from source. Windows uses Tkinter for the app controls and DWM for the native dark window frame, with rounded corners on Windows 11. Its **Firewall** button opens a panel to inspect or add/remove Notering's private-network firewall rules; Windows asks for administrator approval before changing them.

Android uses the Kivy interface in `notering_android.py`; `android/buildozer.spec` describes its APK build.

## Peer sync

Desktop and Android apps automatically discover running Notering peers on the same local network. Choose a discovered peer or enter an address to view its notes without merging them. The comparison list shows each note's source address, marks newer peer copies blue and older copies orange, and offers **Update** for newer copies or **Hide** for older or matching copies. Update imports only that note into your local database; peers do not exchange notes automatically. The terminal interface lists peers with `p`, views their notes with Enter, imports a newer note with `u`, and hides a row with `h`. Discovery advertises only the device name and TCP port over local-network multicast and broadcast. Discovery uses UDP port `47474`, and note-list requests use TCP port `47473` by default.

You can open the peer note comparison directly with an address:

```sh
python3 notering.py --peer 192.168.1.42:47473
python3 notering.py --tui --peer 192.168.1.42:47473
```

Both devices must be able to reach each other over TCP. Allow inbound port `47473` and local-network multicast/broadcast on UDP port `47474` in the host firewall, or choose another sync port with `--listen`; connect to custom ports with `host:port`. Discovery is local-network only; peers outside the LAN need a reachable address and manual connection. This is direct peer sync and does not use a relay service. Android may pause sync while the app is backgrounded.

Each install stores its database locally. On desktop the path is `~/.local/share/notering/notes.sqlite3`; set `NOTERING_DB` to choose another path. Android uses its app data directory. Conflicting edits use the latest UTC timestamp, and deletions sync as tombstones.

## Build

Linux or Windows desktop executable:

```sh
python -m pip install pyinstaller
pyinstaller --onefile --name Notering notering.py
```

Windows builds require Windows; Android APK builds use Buildozer and the Android SDK/NDK. The included GitHub Actions workflow builds those versions automatically.

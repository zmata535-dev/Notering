#!/usr/bin/env python3
"""Notering: a small peer-to-peer notes app with GUI and terminal interfaces."""
from __future__ import annotations

import argparse
import concurrent.futures
import importlib
import json
import os
import socket
import socketserver
import sqlite3
import struct
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

APP = "Notering"
DB_PATH = Path(os.environ.get("NOTERING_DB", Path.home() / ".local/share/notering/notes.sqlite3"))
BG, PANEL, FIELD, FG, MUTED, ACCENT = "#111318", "#191c23", "#222630", "#e7eaf0", "#8d96a8", "#abc7ff"
DEFAULT_NOTE_COLOR = FIELD
NOTE_COLOR_PRESETS = (
    ("Midnight", "#20243a", "dark"),
    ("Forest", "#20392f", "dark"),
    ("Plum", "#38263f", "dark"),
    ("Ocean", "#1c3948", "dark"),
    ("Graphite", "#222630", "dark"),
    ("Rose", "#f5dfe5", "light"),
    ("Peach", "#ffe4cf", "light"),
    ("Lemon", "#fff2c2", "light"),
    ("Mint", "#dff1e3", "light"),
    ("Sky", "#dceafa", "light"),
)
NOTE_COLOR_MAP = {color.lower(): name for name, color, _kind in NOTE_COLOR_PRESETS}
PEER_OLDER = "#f4a261"
PEER_NEWER = "#69aefc"


def note_text_colors(background):
    """Return readable text and shadow colors for a #RRGGBB background."""
    try:
        red, green, blue = (int(background[index:index + 2], 16) / 255
                            for index in (1, 3, 5))
    except (TypeError, ValueError):
        background = DEFAULT_NOTE_COLOR
        red, green, blue = (int(background[index:index + 2], 16) / 255
                            for index in (1, 3, 5))

    def linear(channel):
        return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4

    luminance = 0.2126 * linear(red) + 0.7152 * linear(green) + 0.0722 * linear(blue)
    white_contrast = 1.05 / (luminance + 0.05)
    black_contrast = (luminance + 0.05) / 0.05
    foreground = "#ffffff" if white_contrast >= black_contrast else "#171717"
    shadow = "#000000" if foreground == "#ffffff" else "#ffffff"
    return foreground, shadow


def peer_note_status(local_note, remote_note):
    if local_note is None:
        return "New on peer", PEER_NEWER
    if remote_note.get("updated", "") > local_note.get("updated", ""):
        return "Peer newer", PEER_NEWER
    if remote_note.get("updated", "") < local_note.get("updated", ""):
        return "Peer older", PEER_OLDER
    return "Same version", MUTED


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def clock_header_text(separator=" · ") -> str:
    now = datetime.now().astimezone()
    local = now.strftime("%Y-%m-%d %H:%M:%S")
    zone = now.tzname() or "Local"
    utc = now.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return f"UTC {utc}{separator}Local {local} {zone}"


class Store:
    def __init__(self, path: Path = DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.lock = threading.RLock()
        with self.db:
            self.db.execute("""CREATE TABLE IF NOT EXISTS notes (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
                updated TEXT NOT NULL, deleted INTEGER NOT NULL DEFAULT 0,
                origin TEXT NOT NULL DEFAULT '', color TEXT NOT NULL DEFAULT '#222630')""")
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(notes)")}
            if "color" not in columns:
                self.db.execute("ALTER TABLE notes ADD COLUMN color TEXT NOT NULL DEFAULT '#222630'")

    def all(self):
        with self.lock:
            return [dict(zip(("id", "title", "body", "updated", "deleted", "origin", "color"), r))
                    for r in self.db.execute("SELECT id,title,body,updated,deleted,origin,color FROM notes")]

    def put(self, note):
        if not all(k in note for k in ("id", "title", "body", "updated")): return False
        with self.lock, self.db:
            old = self.db.execute("SELECT updated,color FROM notes WHERE id=?", (note["id"],)).fetchone()
            if old and old[0] >= note["updated"]: return False
            color = str(note.get("color", old[1] if old else DEFAULT_NOTE_COLOR)).lower()
            if color not in NOTE_COLOR_MAP:
                color = DEFAULT_NOTE_COLOR
            self.db.execute("INSERT OR REPLACE INTO notes VALUES(?,?,?,?,?,?,?)",
                (str(note["id"]), str(note["title"]), str(note["body"]), str(note["updated"]),
                 int(note.get("deleted", 0)), str(note.get("origin", "peer")),
                 color))
        return True

    def create(self, title="Untitled"):
        import uuid
        note = dict(id=uuid.uuid4().hex, title=title, body="", updated=utc_now(), deleted=0,
                    origin=socket.gethostname(), color=DEFAULT_NOTE_COLOR)
        self.put(note)
        return note


class PeerServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    def __init__(self, addr, store, on_change):
        self.store, self.on_change = store, on_change
        super().__init__(addr, PeerHandler)


class PeerHandler(socketserver.StreamRequestHandler):
    def handle(self):
        try:
            line = self.rfile.readline(8_000_001)
            packet = json.loads(line)
            if packet.get("type") != "notering-sync" or packet.get("version") != 1: return
            mode = packet.get("mode")
            if mode == "ping":
                notes = []
            else:
                notes = self.server.store.all()
            if mode == "get":
                note_id = packet.get("id")
                notes = [note for note in notes if note["id"] == note_id]
            elif mode != "ping":
                notes = [{key: note[key] for key in
                          ("id", "title", "updated", "deleted", "origin", "color")}
                         for note in notes]
            response = json.dumps({"type": "notering-sync", "version": 1,
                                   "notes": notes}, separators=(",", ":")).encode()+b"\n"
            self.wfile.write(response)
        except (OSError, ValueError, TypeError):
            return


class Sync:
    DISCOVERY_GROUP = "239.255.47.73"
    DISCOVERY_PORT = 47474

    def __init__(self, store):
        self.store = store
        self.server = None
        self.on_change = lambda: None
        self.remote_notes = {}
        self.instance_id = uuid.uuid4().hex
        self._discovered = {}
        self._announced = {}
        self._last_probe = {}
        self._discovery_lock = threading.Lock()
        self._discovery_thread = None
        self._probe_pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=4, thread_name_prefix="notering-peer-probe")

    def listen(self, host="0.0.0.0", port=47473):
        if not self.server:
            self.server = PeerServer((host, port), self.store, self.on_change)
            threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.start_discovery(self.server.server_address[1])
        return self.server.server_address

    def start_discovery(self, port=47473):
        if self._discovery_thread and self._discovery_thread.is_alive():
            return
        self._discovery_thread = threading.Thread(
            target=self._discover_loop, args=(port,), daemon=True
        )
        self._discovery_thread.start()

    def _discover_loop(self, port):
        group = socket.inet_aton(self.DISCOVERY_GROUP)
        while True:
            sock = None
            try:
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.bind(("", self.DISCOVERY_PORT))
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                                group + socket.inet_aton("0.0.0.0"))
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
                sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
                sock.settimeout(1)
                break
            except OSError:
                if sock:
                    try: sock.close()
                    except OSError: pass
                time.sleep(5)

        next_announce = 0
        while True:
            now = time.monotonic()
            if now >= next_announce:
                packet = json.dumps({"type": "notering-discovery", "version": 1,
                                     "id": self.instance_id, "name": socket.gethostname(),
                                     "port": port}, separators=(",", ":")).encode()
                interfaces = self._ipv4_interfaces()
                sent = False
                for address, broadcast in interfaces:
                    sender = None
                    try:
                        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM,
                                               socket.IPPROTO_UDP)
                        sender.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                        sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
                        sender.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF,
                                          socket.inet_aton(address))
                        sender.bind((address, 0))
                        sender.sendto(packet, (self.DISCOVERY_GROUP, self.DISCOVERY_PORT))
                        sender.sendto(packet, (broadcast or "255.255.255.255",
                                               self.DISCOVERY_PORT))
                        sent = True
                    except OSError:
                        pass
                    finally:
                        if sender:
                            sender.close()
                if not sent:
                    for destination in (self.DISCOVERY_GROUP, "255.255.255.255"):
                        try: sock.sendto(packet, (destination, self.DISCOVERY_PORT))
                        except OSError: pass
                next_announce = now + 3
            try:
                packet, address = sock.recvfrom(2048)
                peer = json.loads(packet)
                peer_port = int(peer.get("port", 0))
                if (peer.get("type") == "notering-discovery" and peer.get("version") == 1
                        and peer.get("id") and peer.get("id") != self.instance_id
                        and 1 <= peer_port <= 65535):
                    key = (address[0], peer_port)
                    seen = time.monotonic()
                    should_probe = False
                    with self._discovery_lock:
                        name = str(peer.get("name") or address[0])[:128]
                        self._announced[key] = (name, seen)
                        if seen - self._last_probe.get(key, 0) >= 4:
                            self._last_probe[key] = seen
                            should_probe = True
                    if should_probe:
                        self._probe_pool.submit(self._probe_peer, key, name, seen)
            except socket.timeout:
                pass
            except (OSError, ValueError, TypeError, AttributeError):
                continue
            with self._discovery_lock:
                self._announced = {key: value for key, value in self._announced.items()
                                   if now - value[1] < 12}
                self._discovered = {key: value for key, value in self._discovered.items()
                                    if now - value[1] < 12}
                self._last_probe = {key: value for key, value in self._last_probe.items()
                                    if now - value < 60}

    @staticmethod
    def _ipv4_interfaces():
        """Return local IPv4 addresses and subnet broadcast addresses."""
        interfaces = {}
        # getaddrinfo works on Windows, where fcntl is not available.
        try:
            for result in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                address = result[4][0]
                if not address.startswith("127."):
                    interfaces[address] = None
        except OSError:
            pass
        # On Linux and Android, ioctl gives every configured address and netmask.
        try:
            import fcntl
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                for _index, name in socket.if_nameindex():
                    request = struct.pack("256s", name.encode("ascii")[:15])
                    try:
                        address_data = fcntl.ioctl(probe.fileno(), 0x8915, request)
                        mask_data = fcntl.ioctl(probe.fileno(), 0x891B, request)
                        address = socket.inet_ntoa(address_data[20:24])
                        mask = socket.inet_ntoa(mask_data[20:24])
                        if not address.startswith("127."):
                            address_int = struct.unpack("!I", socket.inet_aton(address))[0]
                            mask_int = struct.unpack("!I", socket.inet_aton(mask))[0]
                            broadcast = socket.inet_ntoa(struct.pack(
                                "!I", address_int | (~mask_int & 0xffffffff)))
                            interfaces[address] = broadcast
                    except OSError:
                        continue
            finally:
                probe.close()
        except (ImportError, OSError, AttributeError):
            pass
        return [(address, broadcast) for address, broadcast in interfaces.items()]

    def _probe_peer(self, key, name, announced_at):
        """Only publish a peer after it answers Notering's TCP protocol."""
        host, port = key
        try:
            with socket.create_connection(key, timeout=1.5) as connection:
                connection.settimeout(1.5)
                request = json.dumps({"type": "notering-sync", "version": 1,
                                      "mode": "ping"}, separators=(",", ":"))
                connection.sendall(request.encode() + b"\n")
                response = json.loads(connection.makefile("rb").readline(8_000_001))
            if response.get("type") != "notering-sync" or response.get("version") != 1:
                return
        except (OSError, ValueError, TypeError, AttributeError):
            return
        with self._discovery_lock:
            current = self._announced.get(key)
            if current and current[1] >= announced_at and time.monotonic() - current[1] < 12:
                self._discovered[key] = (name, current[1])

    def discovered_peers(self):
        with self._discovery_lock:
            now = time.monotonic()
            self._discovered = {key: value for key, value in self._discovered.items()
                                if now - value[1] < 12}
            peers = list(self._discovered.items())
        return [{"host": host, "port": port, "name": name}
                for (host, port), (name, _seen) in sorted(peers)]

    @staticmethod
    def _parse_address(address, port=47473):
        host = address
        if ":" in address:
            host, portstr = address.rsplit(":", 1)
            port = int(portstr)
        if not host or not 1 <= int(port) <= 65535:
            raise ValueError("Enter a valid peer address")
        return host, int(port), f"{host}:{int(port)}"

    def connect(self, address, port=47473, on_result=None):
        """Fetch a peer's notes for review without merging them locally."""
        try:
            host, port, source = self._parse_address(address, port)
        except ValueError as exc:
            if on_result:
                on_result(str(address), [], str(exc))
                return
            raise
        threading.Thread(target=self._fetch_peer,
                         args=(host, port, source, on_result), daemon=True).start()

    def _fetch_peer(self, host, port, source, on_result=None):
        notes = []
        error = None
        try:
            source, notes = self.fetch_peer_now(source)
        except (OSError, ValueError, TypeError) as exc:
            error = str(exc) or "Could not read notes from this peer"
        if on_result:
            on_result(source, notes, error)

    def fetch_peer_now(self, address):
        return self._request_peer(address, "list")

    def fetch_peer_note_now(self, address, note_id):
        source, notes = self._request_peer(address, "get", note_id)
        if not notes:
            raise ValueError("This note is no longer available on the peer")
        return source, notes[0]

    def _request_peer(self, address, mode, note_id=None):
        host, port, source = self._parse_address(address)
        with socket.create_connection((host, port), timeout=3) as connection:
            connection.settimeout(3)
            request = {"type": "notering-sync", "version": 1, "mode": mode, "notes": []}
            if note_id is not None:
                request["id"] = note_id
            request = json.dumps(request, separators=(",", ":")).encode() + b"\n"
            connection.sendall(request)
            packet = json.loads(connection.makefile("rb").readline(8_000_001))
        if packet.get("type") != "notering-sync" or packet.get("version") != 1:
            raise ValueError("Peer returned an invalid response")
        notes = [note for note in packet.get("notes", [])[:10000] if isinstance(note, dict)]
        if mode == "list":
            self.remote_notes[source] = notes
        return source, notes

    def update_note_from_peer(self, address, note_id, on_result=None):
        threading.Thread(target=self._update_note_from_peer,
                         args=(address, note_id, on_result), daemon=True).start()

    def _update_note_from_peer(self, address, note_id, on_result=None):
        source, remote_note, changed, error = str(address), None, False, None
        try:
            source, remote_note = self.fetch_peer_note_now(address, note_id)
            if not remote_note or remote_note.get("deleted"):
                error = "This note is no longer available on the peer"
            else:
                changed = self.store.put(remote_note)
                if changed:
                    self.on_change()
                else:
                    error = "The local note is already as new or newer"
        except (OSError, ValueError, TypeError) as exc:
            error = str(exc) or "Could not update this note from the peer"
        if on_result:
            on_result(source, note_id, changed, remote_note, error)

class Gui:
    def __init__(self, store, sync):
        import tkinter
        self.tk = tkinter
        self.store, self.sync = store, sync
        self.root = tkinter.Tk()
        self.root.title("Notering")
        self.root.geometry("980x660")
        self.root.minsize(720, 480)
        self.root.configure(bg=BG)
        self.root.option_add("*Font", ("monospace", 10))
        self._apply_windows_dwm_frame()
        self.firewall_port = (sync.server.server_address[1] if sync.server else 47473)
        self.selected = None
        self.editing = False
        self.saving = None
        self._layout()
        self.sync.on_change = lambda: self.root.after(0, self.refresh)
        self.refresh()
        self._update_clock_header()

    def _apply_windows_dwm_frame(self):
        if sys.platform != "win32":
            return
        try:
            import ctypes
            from ctypes import wintypes

            self.root.update_idletasks()
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
            user32.GetAncestor.restype = wintypes.HWND
            dwm = ctypes.WinDLL("dwmapi")
            set_attribute = dwm.DwmSetWindowAttribute
            set_attribute.argtypes = [wintypes.HWND, wintypes.DWORD,
                                      ctypes.c_void_p, wintypes.DWORD]
            set_attribute.restype = wintypes.HRESULT
            child_hwnd = wintypes.HWND(self.root.winfo_id())
            hwnd = user32.GetAncestor(child_hwnd, 2) or child_hwnd

            def set_value(attribute, value):
                return set_attribute(hwnd, attribute, ctypes.byref(value),
                                     ctypes.sizeof(value)) == 0

            enabled = wintypes.BOOL(True)
            if not set_value(20, enabled):
                # Older Windows 10 builds exposed the immersive dark frame as 19.
                set_value(19, enabled)

            def colorref(hex_color):
                color = hex_color.lstrip("#")
                red, green, blue = (int(color[index:index + 2], 16)
                                    for index in (0, 2, 4))
                return wintypes.DWORD(red | (green << 8) | (blue << 16))

            set_value(35, colorref(PANEL))  # DWMWA_CAPTION_COLOR
            set_value(36, colorref(FG))     # DWMWA_TEXT_COLOR
            set_value(34, colorref(BG))     # DWMWA_BORDER_COLOR
            set_value(33, wintypes.DWORD(2))  # DWMWCP_ROUND on Windows 11
        except (AttributeError, OSError, TypeError, ValueError):
            # Keep the app usable when DWM styling is unavailable.
            return

    def _update_clock_header(self):
        self.clock_label.config(text=clock_header_text())
        self.root.after(1000, self._update_clock_header)

    def _layout(self):
        tk = self.tk
        header = tk.Frame(self.root, bg=PANEL, padx=18, pady=10); header.pack(fill="x")
        toolbar = tk.Frame(header, bg=PANEL); toolbar.pack(fill="x")
        tk.Label(toolbar, text="Notering", bg=PANEL, fg=FG, font=("monospace", 16, "bold")).pack(side="left")
        tk.Button(toolbar, text="+ New", command=self.new, bg=ACCENT, fg=BG, relief="flat", padx=12).pack(side="right")
        tk.Button(toolbar, text="Connect peer", command=self.connect, bg=FIELD, fg=FG, relief="flat", padx=12).pack(side="right", padx=8)
        tk.Button(toolbar, text="Quit", command=self.quit_app, bg=FIELD, fg=FG,
                  relief="flat", padx=12).pack(side="right", padx=8)
        if sys.platform == "win32":
            tk.Button(toolbar, text="Firewall", command=self.open_firewall_panel,
                      bg=FIELD, fg=FG, relief="flat", padx=12).pack(side="right", padx=8)
        self.clock_label = tk.Label(header, text=clock_header_text(), bg=PANEL, fg=MUTED,
                                    anchor="w", pady=5)
        self.clock_label.pack(fill="x")
        body = tk.Frame(self.root, bg=BG); body.pack(fill="both", expand=True, padx=16, pady=16)
        self.sidebar = tk.Frame(body, bg=PANEL, width=208); self.sidebar.pack(side="left", fill="y"); self.sidebar.pack_propagate(False)
        self.listing = tk.Frame(self.sidebar, bg=PANEL); self.listing.pack(fill="both", expand=True, padx=8, pady=8)
        self.editor = tk.Frame(body, bg=PANEL); self.editor.pack(side="left", fill="both", expand=True, padx=(12,0))
        self.title = tk.Entry(self.editor, bg=FIELD, fg=FG, insertbackground=FG,
                              disabledforeground=FG, highlightthickness=1,
                              highlightbackground="#000000", highlightcolor=ACCENT,
                              relief="flat", font=("monospace", 15), borderwidth=0)
        self.title.pack(fill="x", padx=18, pady=(18,10), ipady=10)
        self.title.bind("<KeyRelease>", self.schedule_save)
        self.body_area = tk.Frame(self.editor, bg=FIELD)
        self.body_area.pack(fill="both", expand=True, padx=18, pady=(0,10))
        self.text = tk.Text(self.body_area, bg=FIELD, fg=FG, insertbackground=FG,
                            selectbackground="#3b4b68", selectforeground="#ffffff",
                            highlightthickness=1, highlightbackground="#000000",
                            highlightcolor=ACCENT,
                            relief="flat", wrap="word", undo=True, padx=14, pady=14,
                            font=("monospace", 11))
        self.text.pack(fill="both", expand=True)
        self.text.bind("<KeyRelease>", self.schedule_save)
        self.empty_state = tk.Label(
            self.body_area, text="Select one of the notes or create a new one with + New",
            bg=FIELD, fg=MUTED, font=("monospace", 18, "bold"), justify="center",
            wraplength=480)
        self.empty_state.place(relx=0.5, rely=0.5, anchor="center")
        self.body_area.bind("<Configure>", lambda event: self.empty_state.config(
            wraplength=max(180, event.width - 48)))
        self.title.config(state="disabled")
        self.text.config(state="disabled")
        footer = tk.Frame(self.editor, bg=PANEL); footer.pack(fill="x", padx=18, pady=(0,14))
        self.timestamp = tk.Label(footer, text="", bg=PANEL, fg=MUTED); self.timestamp.pack(side="left")
        self.color_menu = tk.Menu(self.root, tearoff=0, bg=PANEL, fg=FG,
                                  activebackground=ACCENT, activeforeground=BG)
        for kind, label in (("dark", "Dark palettes"), ("light", "Light pastel palettes")):
            if kind == "light":
                self.color_menu.add_separator()
            self.color_menu.add_command(label=label, state="disabled", background=PANEL,
                                        foreground=MUTED)
            for name, color, preset_kind in NOTE_COLOR_PRESETS:
                if preset_kind != kind:
                    continue
                foreground, _shadow = note_text_colors(color)
                self.color_menu.add_command(
                    label=f"  {name}", background=color, foreground=foreground,
                    activebackground=color, activeforeground=foreground,
                    command=lambda value=color: self.set_note_color(value))
        self.color_button = tk.Menubutton(footer, text="Background ▾", menu=self.color_menu,
                                          bg=FIELD, fg=FG, relief="flat", state="disabled")
        self.color_button.pack(side="right", padx=(8, 0))
        self.edit_button = tk.Button(footer, text="Edit", command=self.toggle_edit,
                                     bg=FIELD, fg=FG, relief="flat")
        self.edit_button.pack(side="right", padx=(8,0))
        self.edit_button.config(state="disabled")
        tk.Button(footer, text="Delete", command=self.delete, bg=FIELD, fg=MUTED, relief="flat").pack(side="right")
        self.status = tk.Label(self.root, text="●  Local · share your address to sync", bg=BG, fg=MUTED, anchor="w", padx=18, pady=8); self.status.pack(fill="x")

    def refresh(self):
        notes = sorted((n for n in self.store.all() if not n["deleted"]), key=lambda n:n["updated"], reverse=True)
        for w in self.listing.winfo_children(): w.destroy()
        for n in notes:
            active = self.selected == n["id"]
            btn = self.tk.Button(self.listing, text=(n["title"] or "Untitled")+"\n"+n["updated"].replace("T", " ")[:19]+" UTC", anchor="w", justify="left", command=lambda x=n:self.select(x), bg=FIELD if active else PANEL, fg=FG if active else MUTED, relief="flat", padx=12, pady=10)
            btn.pack(fill="x", pady=2)
        if self.selected and not any(n["id"] == self.selected for n in notes):
            self.selected = None
        if not self.selected:
            self.editing = False
            self.title.config(state="normal")
            self.text.config(state="normal")
            self.title.delete(0, "end")
            self.text.delete("1.0", "end")
            self.timestamp.config(text="")
            self.title.config(state="disabled")
            self.text.config(state="disabled")
            self.edit_button.config(text="Edit", state="disabled")
            self.color_button.config(state="disabled")
            self._apply_note_colors(DEFAULT_NOTE_COLOR)
            self.empty_state.place(relx=0.5, rely=0.5, anchor="center")
        else:
            self.empty_state.place_forget()
            note = next((item for item in notes if item["id"] == self.selected), None)
            if note:
                self._apply_note_colors(note.get("color", DEFAULT_NOTE_COLOR))
        if not self.sync.server:
            try:
                host, port = self.sync.listen()
                self.status.config(text=f"●  Listening on {socket.gethostbyname(socket.gethostname())}:{port} · connect a peer", fg="#a6d189")
            except OSError: self.status.config(text="●  Local · peer listener unavailable", fg=MUTED)

    def select(self, n, refresh=True):
        if self.selected and self.selected != n["id"]:
            if self.saving:
                self.root.after_cancel(self.saving)
                self.saving = None
            self.save()
        elif self.selected == n["id"] and self.editing:
            if self.saving:
                self.root.after_cancel(self.saving)
                self.saving = None
            self.save()
        self.selected = n["id"]
        self.editing = False
        self.empty_state.place_forget()
        self.edit_button.config(text="Edit", state="normal")
        self.color_button.config(state="normal")
        self.title.config(state="normal")
        self.text.config(state="normal")
        self.title.delete(0, "end"); self.title.insert(0, n["title"])
        self.text.delete("1.0", "end"); self.text.insert("1.0", n["body"])
        self.title.config(state="disabled")
        self.text.config(state="disabled")
        self.timestamp.config(text=f"Updated {n['updated']} · UTC")
        self._apply_note_colors(n.get("color", DEFAULT_NOTE_COLOR))
        if refresh: self.refresh()

    def _apply_note_colors(self, background):
        foreground, shadow = note_text_colors(background)
        self.title.config(bg=background, fg=foreground, insertbackground=foreground,
                          disabledforeground=foreground, highlightbackground=shadow)
        self.text.config(bg=background, fg=foreground, insertbackground=foreground,
                         selectforeground=background, selectbackground=foreground,
                         highlightbackground=shadow)

    def set_note_color(self, color):
        note = next((item for item in self.store.all() if item["id"] == self.selected), None)
        if not note or note.get("color", DEFAULT_NOTE_COLOR) == color:
            return
        note.update(color=color, updated=utc_now())
        if self.store.put(note):
            self._apply_note_colors(color)
            self.timestamp.config(text=f"Updated {note['updated']} · UTC")
            self.refresh()

    def save(self):
        if not self.selected or not self.editing: return
        n = next((x for x in self.store.all() if x["id"] == self.selected), None)
        if not n: return
        title = self.title.get().strip() or "Untitled"
        body = self.text.get("1.0", "end-1c")
        if (title, body) == (n["title"], n["body"]): return
        n.update(title=title, body=body, updated=utc_now())
        if self.store.put(n):
            self.timestamp.config(text=f"Updated {n['updated']} · UTC")
            self.refresh()

    def toggle_edit(self):
        if not self.selected: return
        if self.editing:
            if self.saving:
                self.root.after_cancel(self.saving)
                self.saving = None
            self.save()
            self.editing = False
            self.title.config(state="disabled")
            self.text.config(state="disabled")
            self.edit_button.config(text="Edit")
        else:
            self.editing = True
            self.title.config(state="normal")
            self.text.config(state="normal")
            self.edit_button.config(text="Done")
            self.title.focus_set()

    def schedule_save(self, _=None):
        if not self.editing: return
        if self.saving: self.root.after_cancel(self.saving)
        self.saving = self.root.after(450, self._save_refresh)

    def _save_refresh(self): self.saving = None; self.save()

    def new(self):
        if self.saving:
            self.root.after_cancel(self.saving)
            self.saving = None
        self.save()
        n = self.store.create()
        self.select(n, refresh=False)
        self.editing = True
        self.title.config(state="normal")
        self.text.config(state="normal")
        self.edit_button.config(text="Done", state="normal")
        self.refresh()

    def delete(self):
        if not self.selected: return
        if self.saving:
            self.root.after_cancel(self.saving)
            self.saving = None
        self.editing = False
        n = next((x for x in self.store.all() if x["id"] == self.selected), None)
        if n:
            n.update(deleted=1, updated=utc_now()); self.store.put(n)
        self.selected = None; self.refresh()

    def quit_app(self):
        if self.saving:
            self.root.after_cancel(self.saving)
            self.saving = None
        self.save()
        self.root.destroy()

    def connect(self):
        tk = self.tk
        if self.editing:
            self.toggle_edit()
        dialog = tk.Toplevel(self.root)
        dialog.title("Find peers")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.configure(bg=PANEL)
        dialog.geometry("420x360")
        tk.Label(dialog, text="Nearby peers on this network", bg=PANEL, fg=FG).pack(
            anchor="w", padx=14, pady=(14, 6))
        peers = tk.Listbox(dialog, bg=FIELD, fg=FG, selectbackground="#3b4b68",
                           relief="flat", borderwidth=0)
        peers.pack(fill="both", expand=True, padx=14, pady=6)
        addresses = []

        def refresh_peers():
            if not dialog.winfo_exists():
                return
            found = self.sync.discovered_peers()
            addresses[:] = [f"{peer['host']}:{peer['port']}" for peer in found]
            peers.delete(0, "end")
            for peer in found:
                peers.insert("end", f"{peer['name']}  ·  {peer['host']}:{peer['port']}")
            if not found:
                peers.insert("end", "Searching for Notering peers…")
            dialog.after(2000, refresh_peers)

        refresh_peers()

        tk.Label(dialog, text="Or enter an address", bg=PANEL, fg=MUTED).pack(
            anchor="w", padx=14, pady=(8, 2))
        address = tk.Entry(dialog, bg=FIELD, fg=FG, insertbackground=FG, relief="flat")
        address.pack(fill="x", padx=14, pady=6, ipady=6)

        def connect_selected():
            selection = peers.curselection()
            peer = addresses[selection[0]] if selection and selection[0] < len(addresses) else address.get().strip()
            if peer:
                self.status.config(text=f"●  Reading notes from {peer}", fg=ACCENT)
                self.sync.connect(peer, on_result=lambda source, notes, error:
                                  self.root.after(0, lambda: self.show_peer_notes(source, notes, error)))
                dialog.destroy()

        tk.Button(dialog, text="List peer notes", command=connect_selected, bg=ACCENT, fg=BG,
                  relief="flat", padx=12).pack(anchor="e", padx=14, pady=(4, 14))

    def show_peer_notes(self, source, notes, error=None):
        tk = self.tk
        self.status.config(text=(f"●  Could not read notes from {source}" if error else
                                f"●  Listed notes from {source}"),
                           fg=PEER_OLDER if error else ACCENT)
        dialog = tk.Toplevel(self.root)
        dialog.title("Peer notes")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.configure(bg=PANEL)
        dialog.geometry("560x460")
        tk.Label(dialog, text=f"Notes from {source}", bg=PANEL, fg=FG,
                 font=("monospace", 13, "bold")).pack(anchor="w", padx=16, pady=(16, 8))
        rows = tk.Frame(dialog, bg=PANEL)
        rows.pack(fill="both", expand=True, padx=12, pady=8)
        if error:
            tk.Label(rows, text=f"Could not read peer notes: {error}", bg=PANEL,
                     fg=PEER_OLDER, anchor="w", justify="left", wraplength=500).pack(fill="x")
        else:
            local = {note["id"]: note for note in self.store.all()}
            active_notes = [note for note in notes if not note.get("deleted")]
            for note in sorted(active_notes, key=lambda item: item.get("updated", ""), reverse=True):
                status, color = peer_note_status(local.get(note["id"]), note)
                row = tk.Frame(rows, bg=FIELD, padx=10, pady=8)
                row.pack(fill="x", pady=3)
                details = tk.Frame(row, bg=FIELD)
                details.pack(side="left", fill="both", expand=True)
                title_label = tk.Label(details, text=note.get("title") or "Untitled", bg=FIELD, fg=color,
                                       font=("monospace", 11, "bold"), anchor="w")
                title_label.pack(fill="x")
                detail_label = tk.Label(
                    details,
                    text=f"{status} · Updated {note.get('updated', '')[:19]} UTC\nSource address: {source}",
                    bg=FIELD, fg=MUTED, justify="left", anchor="w", wraplength=390)
                detail_label.pack(fill="x")
                action = tk.Button(row, text="Update" if status in ("Peer newer", "New on peer") else "Hide",
                                   bg=ACCENT if status in ("Peer newer", "New on peer") else PANEL,
                                   fg=BG if status in ("Peer newer", "New on peer") else FG,
                                   relief="flat", padx=10)
                action.pack(side="right", padx=(10, 0))

                def apply_update_result(source_value, note_id, changed, remote_note, error,
                                        row=row, action=action, title_label=title_label,
                                        detail_label=detail_label):
                    stored = next((item for item in self.store.all()
                                   if item["id"] == note_id), None)
                    current = stored if stored and not stored["deleted"] else None
                    status_now, color_now = peer_note_status(stored, remote_note or {})
                    if changed:
                        detail_label.config(
                            text=f"Updated from peer · {remote_note.get('updated', '')[:19]} UTC\n"
                                 f"Source address: {source_value}")
                        title_label.config(fg=MUTED)
                        action.config(text="Hide", state="normal", bg=PANEL, fg=FG)
                        if self.selected == note_id:
                            self.editing = False
                            self.select(current)
                    elif remote_note and status_now not in ("Peer newer", "New on peer"):
                        detail_label.config(text=f"{status_now} · {error or ''}\nSource address: {source_value}")
                        title_label.config(fg=color_now)
                        action.config(text="Hide", state="normal", bg=PANEL, fg=FG)
                    else:
                        detail_label.config(text=f"{error or 'Update failed'}\nSource address: {source_value}")
                        action.config(text="Update", state="normal", bg=ACCENT, fg=BG)

                def row_action(note_id=note["id"], row=row, action=action,
                               title_label=title_label, detail_label=detail_label,
                               apply=apply_update_result):
                    if action.cget("text") == "Hide":
                        row.destroy()
                        return

                    action.config(text="Updating…", state="disabled")

                    def received(source_value, received_id, changed, remote_note, error):
                        self.root.after(0, lambda: apply(
                            source_value, received_id, changed, remote_note, error,
                            row, action, title_label, detail_label))

                    self.sync.update_note_from_peer(source, note_id, received)

                action.config(command=row_action)
            if not active_notes:
                tk.Label(rows, text="No active notes on this peer.", bg=PANEL,
                         fg=MUTED).pack(anchor="w")
        actions = tk.Frame(dialog, bg=PANEL)
        actions.pack(fill="x", padx=14, pady=(4, 14))
        tk.Button(actions, text="Close", command=dialog.destroy, bg=FIELD, fg=FG,
                  relief="flat", padx=12).pack(side="right")

    def open_firewall_panel(self):
        import subprocess

        tk = self.tk
        dialog = tk.Toplevel(self.root)
        dialog.title("Notering Firewall Access")
        dialog.transient(self.root)
        dialog.configure(bg=PANEL)
        dialog.resizable(False, False)
        tk.Label(dialog, text="Private network access", bg=PANEL, fg=FG,
                 font=("monospace", 12, "bold")).pack(anchor="w", padx=16, pady=(16, 8))
        tk.Label(dialog,
                 text=(f"TCP {self.firewall_port} for note sync\n"
                       "UDP 47474 for peer discovery\n\n"
                       "Rules are limited to the Private profile and local subnet."),
                 bg=PANEL, fg=MUTED, justify="left", anchor="w").pack(
                     fill="x", padx=16, pady=(0, 10))
        status = tk.Label(dialog, text="Checking Windows Firewall…", bg=PANEL,
                          fg=MUTED, justify="left", anchor="w")
        status.pack(fill="x", padx=16, pady=8)
        actions = tk.Frame(dialog, bg=PANEL)
        actions.pack(fill="x", padx=16, pady=(8, 16))

        def refresh_status():
            command = (
                "$names=@('Notering Peer Sync TCP','Notering Peer Discovery UDP'); "
                "$rules=Get-NetFirewallRule -ErrorAction SilentlyContinue | "
                "Where-Object {$_.DisplayName -in $names -and $_.Enabled -eq 'True'}; "
                "if ($rules) {$rules | ForEach-Object {$_.DisplayName}}"
            )
            try:
                result = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                    capture_output=True, text=True, timeout=12,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if result.returncode:
                    status.config(text="Could not read Windows Firewall rule status.")
                    return
                active = set(result.stdout.splitlines())
                tcp = "enabled" if "Notering Peer Sync TCP" in active else "not enabled"
                udp = "enabled" if "Notering Peer Discovery UDP" in active else "not enabled"
                status.config(text=f"TCP sync: {tcp}\nUDP discovery: {udp}")
            except (OSError, subprocess.SubprocessError):
                status.config(text="Could not read Windows Firewall rule status.")

        def request_rule_change(action):
            try:
                launched, error = _launch_elevated_firewall_helper(action, self.firewall_port)
            except (OSError, AttributeError, TypeError, ValueError):
                launched, error = False, 0
            if launched:
                status.config(text="Approve the Windows UAC prompt, then refresh status.")
            elif error == 1223:
                status.config(text="Firewall change canceled.")
            else:
                status.config(text="Could not request administrator approval.")

        tk.Button(actions, text="Allow Notering", command=lambda: request_rule_change("allow"),
                  bg=ACCENT, fg=BG, relief="flat", padx=10).pack(side="left")
        tk.Button(actions, text="Remove rules", command=lambda: request_rule_change("remove"),
                  bg=FIELD, fg=FG, relief="flat", padx=10).pack(side="left", padx=8)
        tk.Button(actions, text="Refresh", command=refresh_status,
                  bg=FIELD, fg=FG, relief="flat", padx=10).pack(side="right")
        refresh_status()

    def run(self): self.root.mainloop()


def tui(store, sync, initial_peer=None):
    import curses
    def draw(stdscr):
        curses.curs_set(1); curses.use_default_colors(); stdscr.keypad(True)
        colored = curses.has_colors()
        if colored:
            curses.start_color()
            try:
                curses.init_pair(1, curses.COLOR_YELLOW, -1)
                curses.init_pair(2, curses.COLOR_BLUE, -1)
            except curses.error:
                colored = False
        h, w = stdscr.getmaxyx()

        def review_peer(stdscr, source, remote_notes):
            local = {note["id"]: note for note in store.all()}
            visible = sorted((note for note in remote_notes if not note.get("deleted")),
                             key=lambda item: item.get("updated", ""), reverse=True)
            selected_remote = 0
            while True:
                stdscr.erase()
                stdscr.addnstr(0,0,"Peer notes · orange older · blue newer · U update · H hide · Esc back",
                               max(1,w-1),curses.A_BOLD)
                stdscr.addnstr(1,0,f"Source address: {source}",max(1,w-1),curses.A_DIM)
                for note_i,note in enumerate(visible[:max(0,h-5)]):
                    state, color = peer_note_status(local.get(note["id"]), note)
                    attr = (curses.color_pair(2) if color == PEER_NEWER else
                            curses.color_pair(1) if color == PEER_OLDER else curses.A_DIM) if colored else curses.A_NORMAL
                    label=f"{note.get('title') or 'Untitled'} · {state} · {note.get('updated','')[:19]} UTC · {source}"
                    if note_i == selected_remote:
                        attr |= curses.A_REVERSE
                    stdscr.addnstr(note_i+3,0,label,max(1,w-1),attr)
                if not visible:
                    stdscr.addnstr(3,0,"No active notes on this peer.",max(1,w-1),curses.A_DIM)
                stdscr.addnstr(h-1,0,"↑↓ select · U update newer · H hide row · Esc back",max(1,w-1),curses.A_DIM)
                stdscr.refresh(); review_key=stdscr.getch()
                if review_key in (27,ord('q')): break
                if review_key in (curses.KEY_UP,ord('k')) and visible:
                    selected_remote = max(0, selected_remote - 1)
                    continue
                if review_key in (curses.KEY_DOWN,ord('j')) and visible:
                    selected_remote = min(len(visible) - 1, selected_remote + 1)
                    continue
                if review_key in (ord('h'),ord('H')) and visible:
                    visible.pop(selected_remote)
                    selected_remote = min(selected_remote, max(0, len(visible) - 1))
                    continue
                if review_key in (ord('u'),ord('U')) and visible:
                    remote = visible[selected_remote]
                    local_note = local.get(remote["id"])
                    state, _ = peer_note_status(local_note, remote)
                    if state not in ("Peer newer", "New on peer"):
                        continue
                    try:
                        source, latest = sync.fetch_peer_note_now(source, remote["id"])
                        if latest and peer_note_status(local.get(latest["id"]), latest)[0] in ("Peer newer", "New on peer"):
                            if store.put(latest):
                                local[latest["id"]] = latest
                                visible[selected_remote] = latest
                                stdscr.addnstr(h-2,0,f"Updated {latest.get('title') or 'note'} from peer",
                                               max(1,w-1),curses.A_DIM)
                            else:
                                stdscr.addnstr(h-2,0,"Local copy is already as new or newer",
                                               max(1,w-1),curses.A_DIM)
                        else:
                            stdscr.addnstr(h-2,0,"Peer copy is no longer newer",
                                           max(1,w-1),curses.A_DIM)
                    except (OSError, ValueError, TypeError) as exc:
                        stdscr.addnstr(h-2,0,f"Could not update note: {exc}",max(1,w-1),curses.A_DIM)
                    stdscr.refresh(); time.sleep(1)
                    continue

        if initial_peer:
            try:
                source, remote_notes = sync.fetch_peer_now(initial_peer)
                review_peer(stdscr, source, remote_notes)
            except (OSError, ValueError, TypeError) as exc:
                stdscr.addnstr(0,0,f"Could not read peer notes: {exc}",max(1,w-1),curses.A_DIM)
                stdscr.refresh(); time.sleep(1)
        idx = -1; notes = []
        while True:
            notes = sorted((n for n in store.all() if not n["deleted"]), key=lambda n:n["updated"], reverse=True)
            if not notes: idx = -1
            elif idx >= len(notes): idx = len(notes)-1
            stdscr.erase(); h,w = stdscr.getmaxyx()
            stdscr.addstr(0,0," Notering  ·  ONLINE NOTES · UTC ", curses.A_REVERSE)
            stdscr.addstr(1,0,"─"*max(1,w-1))
            split = min(30, max(16, w//3))
            for i,n in enumerate(notes[:max(0,(h-5)//2)]):
                row=2+i*2
                label = (n["title"] or "Untitled")[:split-3]
                stdscr.addnstr(row,1,label,split-2,curses.A_REVERSE if i==idx else 0)
                stdscr.addnstr(row+1,3,n["updated"][11:19]+" UTC",max(1,split-4),curses.A_DIM)
            stdscr.addstr(1,split,"│")
            if 0 <= idx < len(notes):
                n=notes[idx]
                stdscr.addnstr(2,split+2,n["title"],max(1,w-split-4),curses.A_BOLD)
                stdscr.addnstr(3,split+2,n["updated"].replace("T", " ")[:19]+" UTC",max(1,w-split-4),curses.A_DIM)
                lines=n["body"].splitlines()
                for j,line in enumerate(lines[:max(0,h-7)]): stdscr.addnstr(j+5,split+2,line,max(1,w-split-4))
            else:
                stdscr.addnstr(2,split+2,"No note selected",max(1,w-split-4),curses.A_DIM)
            peer_count = len(sync.discovered_peers())
            stdscr.addnstr(h-2,0,f"n new  e edit  d delete  ↑↓ select  p peer notes ({peer_count})  q quit",max(1,w-1),curses.A_DIM)
            try: stdscr.refresh(); key=stdscr.getch()
            except curses.error: continue
            if key in (ord('q'), 27): break
            if key in (ord('n'),ord('N')):
                n=store.create(); notes.append(n); idx=len(notes)-1
            elif key in (curses.KEY_UP,ord('k')) and notes: idx=max(0,idx-1)
            elif key in (curses.KEY_DOWN,ord('j')) and notes: idx=min(len(notes)-1,idx+1)
            elif key in (ord('p'),ord('P')):
                peers=sync.discovered_peers()
                if peers:
                    peer_idx=0
                    while True:
                        stdscr.erase()
                        stdscr.addnstr(0,0,"Choose peer to list notes · ↑↓ select · Enter view · Esc cancel",max(1,w-1),curses.A_BOLD)
                        for peer_i,peer in enumerate(peers[:max(1,h-2)]):
                            label=f"{peer['name']}  ·  {peer['host']}:{peer['port']}"
                            stdscr.addnstr(peer_i+2,1,label,max(1,w-2),curses.A_REVERSE if peer_i==peer_idx else 0)
                        stdscr.refresh(); peer_key=stdscr.getch()
                        if peer_key in (27,ord('q')): break
                        if peer_key in (curses.KEY_UP,ord('k')): peer_idx=max(0,peer_idx-1)
                        elif peer_key in (curses.KEY_DOWN,ord('j')): peer_idx=min(min(len(peers),max(1,h-2))-1,peer_idx+1)
                        elif peer_key in (10,13,curses.KEY_ENTER):
                            peer=peers[peer_idx]
                            address=f"{peer['host']}:{peer['port']}"
                            try:
                                source, remote_notes = sync.fetch_peer_now(address)
                                review_peer(stdscr, source, remote_notes)
                            except (OSError, ValueError, TypeError) as exc:
                                stdscr.addnstr(h-1,0,f"Could not read peer notes: {exc}",max(1,w-1),curses.A_DIM)
                                stdscr.refresh(); time.sleep(1)
                            break
                else:
                    stdscr.addnstr(h-1,0,"No peers discovered yet",max(1,w-1),curses.A_DIM)
                    stdscr.refresh(); time.sleep(1)
            elif key in (ord('d'),ord('D')) and 0 <= idx < len(notes):
                n=notes[idx]; n.update(deleted=1,updated=utc_now()); store.put(n)
                idx=-1
            elif key in (ord('e'),ord('E')) and 0 <= idx < len(notes):
                n=notes[idx]
                stdscr.addstr(h-1,0,"Title: "); curses.echo(); title=stdscr.getstr(h-1,7,max(1,w-8)).decode(errors="replace"); curses.noecho()
                stdscr.addstr(h-1,0,"Body: "); curses.echo(); body=stdscr.getstr(h-1,6,max(1,w-7)).decode(errors="replace"); curses.noecho()
                title = title or n["title"]
                if (title, body) != (n["title"], n["body"]):
                    n.update(title=title,body=body,updated=utc_now()); store.put(n)
    curses.wrapper(draw)


def _manage_windows_firewall(action, tcp_port):
    import subprocess

    if not 1 <= tcp_port <= 65535:
        return 2
    rules = (
        "Notering Peer Sync TCP",
        "Notering Peer Discovery UDP",
    )
    if action == "allow":
        commands = (
            ["netsh", "advfirewall", "firewall", "add", "rule", f"name={rules[0]}",
             "dir=in", "action=allow", "protocol=TCP", f"localport={tcp_port}",
             "profile=private", "remoteip=localsubnet"],
            ["netsh", "advfirewall", "firewall", "add", "rule", f"name={rules[1]}",
             "dir=in", "action=allow", "protocol=UDP", "localport=47474",
             "profile=private", "remoteip=localsubnet"],
        )
    elif action == "remove":
        commands = tuple(["netsh", "advfirewall", "firewall", "delete", "rule",
                          f"name={rule}"] for rule in rules)
    else:
        return 2

    failure = 0
    for command in commands:
        try:
            result = subprocess.run(
                command, check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            failure |= result.returncode
        except OSError:
            failure = 1
    return failure


def _launch_elevated_firewall_helper(action, tcp_port):
    import ctypes
    import subprocess
    from ctypes import wintypes

    if getattr(sys, "frozen", False):
        executable = sys.executable
        arguments = ["--firewall-helper", action, "--firewall-port", str(tcp_port)]
    else:
        executable = sys.executable
        arguments = [str(Path(__file__).resolve()), "--firewall-helper", action,
                     "--firewall-port", str(tcp_port)]
    parameters = subprocess.list2cmdline(arguments)
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    shell.ShellExecuteW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                    wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
    shell.ShellExecuteW.restype = ctypes.c_void_p
    result = shell.ShellExecuteW(None, "runas", executable, parameters, None, 0)
    if not result or result <= 32:
        return False, ctypes.get_last_error()
    return True, 0


def main():
    parser=argparse.ArgumentParser(description="Notering peer-to-peer notes")
    parser.add_argument("--tui",action="store_true",help="open terminal interface")
    parser.add_argument("--listen",type=int,default=47473,help="peer sync port")
    parser.add_argument("--peer",help="list notes from host[:port] without syncing")
    parser.add_argument("--firewall-helper",choices=("allow", "remove"),help=argparse.SUPPRESS)
    parser.add_argument("--firewall-port",type=int,default=47473,help=argparse.SUPPRESS)
    args=parser.parse_args()
    if args.firewall_helper:
        if sys.platform != "win32":
            return 2
        return _manage_windows_firewall(args.firewall_helper, args.firewall_port)
    store=Store(); sync=Sync(store)
    try: sync.listen(port=args.listen)
    except OSError: pass
    if args.tui:
        tui(store,sync,args.peer)
    elif sys.platform.startswith("linux"):
        importlib.import_module("notering_gtk").run(store, sync, args.peer)
    else:
        app = Gui(store,sync)
        if args.peer:
            sync.connect(args.peer, on_result=lambda source, notes, error:
                         app.root.after(0, lambda: app.show_peer_notes(source, notes, error)))
        app.run()

if __name__ == "__main__": raise SystemExit(main())

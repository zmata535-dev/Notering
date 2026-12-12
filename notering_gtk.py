"""Native GTK 4 desktop front end for Linux Wayland and X11 sessions."""
from __future__ import annotations

import socket

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import GLib, Gtk, Pango

from notering import (ACCENT, BG, DEFAULT_NOTE_COLOR, FIELD, FG, MUTED, NOTE_COLOR_PRESETS,
                      PANEL, clock_header_text, note_text_colors, utc_now)


PALETTE_CSS = "\n".join(
    f".note-bg-{color[1:]}, .note-bg-{color[1:]} text "
    f"{{ background-color: {color}; color: {note_text_colors(color)[0]}; "
    f"caret-color: {note_text_colors(color)[0]}; "
    f"text-shadow: 1px 1px 2px {note_text_colors(color)[1]}; }}"
    for _name, color, _kind in NOTE_COLOR_PRESETS
)
PALETTE_BUTTON_CSS = "\n".join(
    f"button.palette-{color[1:]} "
    f"{{ background-color: {color}; color: {note_text_colors(color)[0]}; "
    f"text-shadow: 1px 1px 2px {note_text_colors(color)[1]}; }}"
    for _name, color, _kind in NOTE_COLOR_PRESETS
)

CSS = f"""
window {{ background: {BG}; color: {FG}; font-family: monospace; font-size: 10pt; }}
.panel {{ background: {PANEL}; border-radius: 8px; padding: 10px; }}
.muted {{ color: {MUTED}; }}
.app-title {{ font-size: 18pt; font-weight: bold; }}
.status {{ color: {MUTED}; padding: 6px 2px; }}
.online {{ color: #a6d189; }}
entry, textview {{
  background: {FIELD}; color: {FG}; border: 1px solid transparent;
  border-radius: 5px; padding: 10px; caret-color: {FG};
}}
entry:focus, textview:focus {{ border-color: {ACCENT}; }}
button {{
  background: {FIELD}; color: {FG}; border: 0; border-radius: 5px;
  padding: 8px 12px; min-height: 18px;
}}
button:hover {{ background: #303644; }}
button.primary {{ background: {ACCENT}; color: {BG}; font-weight: bold; }}
button.primary:hover {{ background: #c0d5ff; }}
button.note.selected {{ background: {FIELD}; color: {FG}; }}
scrolledwindow {{ border: 0; }}
{PALETTE_CSS}
{PALETTE_BUTTON_CSS}
"""


class NoteringWindow(Gtk.ApplicationWindow):
    def __init__(self, application, store, sync):
        super().__init__(application=application, title="Notering")
        self.store = store
        self.sync = sync
        self.selected = None
        self.editing = False
        self.loading = False
        self.save_source = 0
        self.set_default_size(980, 660)
        self.set_size_request(720, 480)

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS.encode())
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        self._build_ui()
        self.sync.on_change = lambda: GLib.idle_add(self.refresh)
        self.connect("close-request", self._close_request)
        GLib.timeout_add_seconds(1, self._update_clock_header)
        self.refresh()

    def _update_clock_header(self):
        self.clock_label.set_text(clock_header_text())
        return GLib.SOURCE_CONTINUE

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_margin_top(12)
        root.set_margin_bottom(8)
        root.set_margin_start(16)
        root.set_margin_end(16)

        header = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        title = Gtk.Label(label="Notering")
        title.add_css_class("app-title")
        title.set_xalign(0)
        spacer = Gtk.Box(hexpand=True)
        connect = Gtk.Button(label="Connect peer")
        connect.connect("clicked", self.connect_peer)
        new = Gtk.Button(label="+ New")
        new.add_css_class("primary")
        new.connect("clicked", self.new_note)
        quit_button = Gtk.Button(label="Quit")
        quit_button.connect("clicked", lambda *_: self.close())
        toolbar.append(title)
        toolbar.append(spacer)
        toolbar.append(connect)
        toolbar.append(new)
        toolbar.append(quit_button)
        self.clock_label = Gtk.Label(label=clock_header_text(), xalign=0)
        self.clock_label.add_css_class("muted")
        header.append(toolbar)
        header.append(self.clock_label)
        root.append(header)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)

        self.sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.sidebar.add_css_class("panel")
        self.sidebar.set_size_request(208, -1)
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_vexpand(True)
        self.note_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        scroll.set_child(self.note_list)
        self.sidebar.append(scroll)
        body.append(self.sidebar)

        self.editor = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.editor.add_css_class("panel")
        self.title_input = Gtk.Entry()
        self.title_input.add_css_class("note-content")
        self.title_input.set_placeholder_text("Note title")
        self.title_input.connect("changed", self._schedule_save)
        self.editor.append(self.title_input)

        text_scroll = Gtk.ScrolledWindow()
        text_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        text_scroll.set_vexpand(True)
        self.body_input = Gtk.TextView()
        self.body_input.add_css_class("note-content")
        self.body_input.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self.body_buffer = self.body_input.get_buffer()
        self.body_buffer.connect("changed", self._schedule_save)
        text_scroll.set_child(self.body_input)
        self.editor.append(text_scroll)

        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.timestamp = Gtk.Label(label="")
        self.timestamp.add_css_class("muted")
        self.timestamp.set_xalign(0)
        footer.append(self.timestamp)
        footer.append(Gtk.Box(hexpand=True))
        self.palette_button = Gtk.MenuButton(label="Background")
        self.palette_button.set_popover(self._build_palette_popover())
        footer.append(self.palette_button)
        self.edit_button = Gtk.Button(label="Edit")
        self.edit_button.connect("clicked", self.toggle_edit)
        footer.append(self.edit_button)
        delete = Gtk.Button(label="Delete")
        delete.connect("clicked", self.delete_note)
        footer.append(delete)
        self.editor.append(footer)
        body.append(self.editor)
        body.set_vexpand(True)
        root.append(body)

        self.status = Gtk.Label(label="●  Local · share your address to sync")
        self.status.add_css_class("status")
        self.status.set_xalign(0)
        root.append(self.status)
        self.set_child(root)

    def _notes(self):
        return sorted((note for note in self.store.all() if not note["deleted"]),
                      key=lambda note: note["updated"], reverse=True)

    def _clear_note_list(self):
        child = self.note_list.get_first_child()
        while child:
            following = child.get_next_sibling()
            self.note_list.remove(child)
            child = following

    def refresh(self):
        notes = self._notes()
        self._clear_note_list()
        for note in notes:
            label = f"{note['title'] or 'Untitled'}\n{note['updated'].replace('T', ' ')[:19]} UTC"
            note_label = Gtk.Label(label=label, xalign=0)
            note_label.set_justify(Gtk.Justification.LEFT)
            note_label.set_ellipsize(Pango.EllipsizeMode.END)
            button = Gtk.Button(child=note_label)
            button.add_css_class("note")
            if note["id"] == self.selected:
                button.add_css_class("selected")
            button.set_halign(Gtk.Align.FILL)
            button.connect("clicked", lambda _button, item=note: self.select_note(item))
            self.note_list.append(button)

        if self.selected and not any(note["id"] == self.selected for note in notes):
            self.selected = None
        if not self.selected:
            self._set_editor_enabled(False)
        else:
            note = next((item for item in notes if item["id"] == self.selected), None)
            if note:
                self._apply_note_colors(note.get("color", DEFAULT_NOTE_COLOR))

        server = self.sync.server
        if server:
            try:
                host = socket.gethostbyname(socket.gethostname())
                port = server.server_address[1]
                self.status.set_label(f"●  Listening on {host}:{port} · connect a peer")
                self.status.set_css_classes(["status", "online"])
            except OSError:
                self.status.set_label("●  Local · peer listener unavailable")
        else:
            try:
                _, port = self.sync.listen()
                self.status.set_label(f"●  Listening on {socket.gethostbyname(socket.gethostname())}:{port} · connect a peer")
                self.status.set_css_classes(["status", "online"])
            except OSError:
                self.status.set_label("●  Local · peer listener unavailable")

    def _build_palette_popover(self):
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        content.set_margin_top(8)
        content.set_margin_bottom(8)
        content.set_margin_start(8)
        content.set_margin_end(8)
        for kind, heading in (("dark", "Dark"), ("light", "Light pastel")):
            label = Gtk.Label(label=heading, xalign=0)
            label.add_css_class("muted")
            content.append(label)
            for name, color, preset_kind in NOTE_COLOR_PRESETS:
                if preset_kind != kind:
                    continue
                button = Gtk.Button(label=name)
                button.add_css_class(f"palette-{color[1:]}")
                button.connect("clicked", self.set_note_color, color)
                content.append(button)
        popover = Gtk.Popover()
        popover.set_child(content)
        return popover

    def _apply_note_colors(self, color):
        style_class = f"note-bg-{color[1:]}"
        for widget in (self.title_input, self.body_input):
            for _name, preset_color, _kind in NOTE_COLOR_PRESETS:
                widget.remove_css_class(f"note-bg-{preset_color[1:]}")
            widget.add_css_class(style_class)

    def set_note_color(self, _button, color):
        note = next((item for item in self.store.all() if item["id"] == self.selected), None)
        if not note or note.get("color", DEFAULT_NOTE_COLOR) == color:
            return
        note.update(color=color, updated=utc_now())
        if self.store.put(note):
            self._apply_note_colors(color)
            self.timestamp.set_label(f"Updated {note['updated']} · UTC")
            self.sync.broadcast()
            self.palette_button.get_popover().popdown()
            self.refresh()

    def _set_editor_enabled(self, enabled):
        self.title_input.set_sensitive(enabled)
        self.body_input.set_sensitive(enabled)
        self.edit_button.set_sensitive(enabled)
        self.palette_button.set_sensitive(enabled)
        if not enabled:
            self.editing = False
            self.loading = True
            self.title_input.set_text("")
            self.body_buffer.set_text("")
            self.timestamp.set_label("")
            self.loading = False
            self.title_input.set_editable(False)
            self.body_input.set_editable(False)
            self.edit_button.set_label("Edit")
            self._apply_note_colors(DEFAULT_NOTE_COLOR)

    def select_note(self, note, refresh=True):
        if self.selected and self.selected != note["id"]:
            self._cancel_save()
            self.save()
        elif self.selected == note["id"] and self.editing:
            self._cancel_save()
            self.save()
        self.selected = note["id"]
        self.editing = False
        self.loading = True
        self.title_input.set_text(note["title"])
        self.body_buffer.set_text(note["body"])
        self.timestamp.set_label(f"Updated {note['updated']} · UTC")
        self.loading = False
        self._apply_note_colors(note.get("color", DEFAULT_NOTE_COLOR))
        self.title_input.set_editable(False)
        self.body_input.set_editable(False)
        self.edit_button.set_label("Edit")
        self._set_editor_enabled(True)
        if refresh:
            self.refresh()

    def _schedule_save(self, *_):
        if not self.loading and self.selected and self.editing:
            self._cancel_save()
            self.save_source = GLib.timeout_add(450, self._save_timeout)

    def _cancel_save(self):
        if self.save_source:
            GLib.source_remove(self.save_source)
            self.save_source = 0

    def _save_timeout(self):
        self.save_source = 0
        self.save()
        return GLib.SOURCE_REMOVE

    def save(self):
        if not self.selected or not self.editing:
            return
        note = next((item for item in self.store.all() if item["id"] == self.selected), None)
        if not note:
            return
        body = self.body_buffer.get_text(*self.body_buffer.get_bounds(), True)
        title = self.title_input.get_text().strip() or "Untitled"
        if (title, body) == (note["title"], note["body"]):
            return
        note.update(title=title, body=body, updated=utc_now())
        if self.store.put(note):
            self.timestamp.set_label(f"Updated {note['updated']} · UTC")
            self.sync.broadcast()
            self.refresh()

    def toggle_edit(self, *_):
        if not self.selected:
            return
        if self.editing:
            self._cancel_save()
            self.save()
            self.editing = False
            self.title_input.set_editable(False)
            self.body_input.set_editable(False)
            self.edit_button.set_label("Edit")
        else:
            self.editing = True
            self.title_input.set_editable(True)
            self.body_input.set_editable(True)
            self.edit_button.set_label("Done")
            self.title_input.grab_focus()

    def new_note(self, *_):
        self._cancel_save()
        self.save()
        note = self.store.create()
        self.sync.broadcast()
        self.select_note(note, refresh=False)
        self.toggle_edit()
        self.refresh()

    def delete_note(self, *_):
        if not self.selected:
            return
        self._cancel_save()
        note = next((item for item in self.store.all() if item["id"] == self.selected), None)
        if note:
            note.update(deleted=1, updated=utc_now())
            self.store.put(note)
            self.sync.broadcast()
        self.selected = None
        self._set_editor_enabled(False)
        self.refresh()

    def connect_peer(self, *_):
        dialog = Gtk.Dialog(title="Connect peer", transient_for=self, modal=True)
        dialog.set_default_size(380, -1)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Connect", Gtk.ResponseType.OK)
        content = dialog.get_content_area()
        content.set_spacing(8)
        content.set_margin_top(16)
        content.set_margin_bottom(16)
        content.set_margin_start(16)
        content.set_margin_end(16)
        content.append(Gtk.Label(label="Nearby peers on this network", xalign=0))
        peer_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        content.append(peer_list)

        def refresh_peers():
            child = peer_list.get_first_child()
            while child:
                following = child.get_next_sibling()
                peer_list.remove(child)
                child = following
            peers = self.sync.discovered_peers()
            if not peers:
                waiting = Gtk.Label(label="Searching for Notering peers…", xalign=0)
                waiting.add_css_class("muted")
                peer_list.append(waiting)
            for peer in peers:
                address_text = f"{peer['host']}:{peer['port']}"
                peer_button = Gtk.Button(label=f"{peer['name']}  ·  {address_text}")
                peer_button.connect("clicked", lambda _button, address=address_text:
                                    self._connect_to_peer(address, dialog))
                peer_list.append(peer_button)
            return GLib.SOURCE_CONTINUE if dialog.get_visible() else GLib.SOURCE_REMOVE

        content.append(Gtk.Label(label="Or enter an address", xalign=0))
        content.append(Gtk.Label(label="Peer address (host or host:port)", xalign=0))
        address = Gtk.Entry()
        address.set_placeholder_text("192.168.1.42")
        content.append(address)

        def response(dialog, response_id):
            peer = address.get_text().strip()
            if response_id == Gtk.ResponseType.OK and peer:
                self._connect_to_peer(peer, dialog)
            else:
                dialog.destroy()

        dialog.connect("response", response)
        dialog.present()
        refresh_peers()
        GLib.timeout_add_seconds(2, refresh_peers)
        address.grab_focus()

    def _connect_to_peer(self, peer, dialog):
        self.sync.connect(peer)
        self.status.set_label(f"●  Connecting to {peer} · TCP")
        dialog.destroy()

    def _close_request(self, *_):
        self._cancel_save()
        self.save()
        return False


def run(store, sync):
    application = Gtk.Application(application_id="org.notering.Notering")

    def activate(app):
        window = NoteringWindow(app, store, sync)
        window.present()

    application.connect("activate", activate)
    return application.run([])

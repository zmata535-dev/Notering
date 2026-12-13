"""Native GTK 4 desktop front end for Linux Wayland and X11 sessions."""
from __future__ import annotations

import socket

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import GLib, Gtk, Pango

from notering import (ACCENT, BG, DEFAULT_NOTE_COLOR, FIELD, FG, MUTED, NOTE_COLOR_PRESETS,
                      PEER_NEWER, PEER_OLDER, PANEL, clock_header_text,
                      note_text_colors, peer_note_status, utc_now)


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
.empty-state {{ color: {MUTED}; font-size: 18pt; font-weight: bold; text-shadow: 1px 1px 2px #000000; padding: 24px; }}
.peer-older {{ color: #f4a261; }}
.peer-newer {{ color: #69aefc; }}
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
        body_overlay = Gtk.Overlay()
        body_overlay.set_child(text_scroll)
        self.empty_state = Gtk.Label(
            label="Select one of the notes or create a new one with + New")
        self.empty_state.add_css_class("empty-state")
        self.empty_state.set_wrap(True)
        self.empty_state.set_justify(Gtk.Justification.CENTER)
        self.empty_state.set_halign(Gtk.Align.CENTER)
        self.empty_state.set_valign(Gtk.Align.CENTER)
        self.empty_state.set_can_target(False)
        body_overlay.add_overlay(self.empty_state)
        body_overlay.set_vexpand(True)
        self.editor.append(body_overlay)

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
            self.palette_button.get_popover().popdown()
            self.refresh()

    def _set_editor_enabled(self, enabled):
        self.title_input.set_sensitive(enabled)
        self.body_input.set_sensitive(enabled)
        self.edit_button.set_sensitive(enabled)
        self.palette_button.set_sensitive(enabled)
        self.empty_state.set_visible(not enabled)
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
        self.selected = None
        self._set_editor_enabled(False)
        self.refresh()

    def connect_peer(self, *_):
        if self.editing:
            self.toggle_edit()
        dialog = Gtk.Dialog(title="Connect peer", transient_for=self, modal=True)
        dialog.set_default_size(380, -1)
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("List peer notes", Gtk.ResponseType.OK)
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
        self.status.set_label(f"●  Reading notes from {peer}")
        self.sync.connect(peer, on_result=lambda source, notes, error:
                          GLib.idle_add(self.show_peer_notes, source, notes, error))
        dialog.destroy()

    def show_peer_notes(self, source, notes, error=None):
        self.status.set_label((f"●  Could not read notes from {source}" if error else
                               f"●  Listed notes from {source}"))
        dialog = Gtk.Dialog(title="Peer notes", transient_for=self, modal=True)
        dialog.set_default_size(540, 460)
        dialog.add_button("Close", Gtk.ResponseType.CLOSE)
        content = dialog.get_content_area()
        content.set_spacing(8)
        content.set_margin_top(14)
        content.set_margin_bottom(14)
        content.set_margin_start(14)
        content.set_margin_end(14)
        content.append(Gtk.Label(label=f"Notes from {source}", xalign=0))
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_child(rows)
        content.append(scroll)
        if error:
            label = Gtk.Label(label=f"Could not read peer notes: {error}", xalign=0)
            label.add_css_class("peer-older")
            rows.append(label)
        else:
            local = {note["id"]: note for note in self.store.all()}
            active_notes = [note for note in notes if not note.get("deleted")]
            for note in sorted(active_notes, key=lambda item: item.get("updated", ""), reverse=True):
                status, style = peer_note_status(local.get(note["id"]), note)
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                label = Gtk.Label(
                    label=f"{note.get('title') or 'Untitled'} · {status}\n"
                          f"Updated {note.get('updated', '')[:19]} UTC · Source address: {source}",
                    xalign=0, wrap=True, hexpand=True)
                label.add_css_class("peer-older" if style == PEER_OLDER else
                                    "peer-newer" if style == PEER_NEWER else "muted")
                action = Gtk.Button(label="Update" if status in ("Peer newer", "New on peer") else "Hide")
                rows.append(row)
                row.append(label)
                row.append(action)

                def finish(source_value, note_id, changed, remote_note, error,
                           note_label=label, update_button=action):
                    stored = next((item for item in self.store.all()
                                   if item["id"] == note_id), None)
                    current = stored if stored and not stored["deleted"] else None
                    status_now, style_now = peer_note_status(stored, remote_note or {})
                    if changed:
                        note_label.set_label(
                            f"{remote_note.get('title') or 'Untitled'} · Updated from peer\n"
                            f"Updated {remote_note.get('updated', '')[:19]} UTC · Source address: {source_value}")
                        note_label.remove_css_class("peer-newer")
                        note_label.add_css_class("muted")
                        update_button.set_label("Hide")
                        if self.selected == note_id:
                            self.select_note(current)
                    elif remote_note and status_now not in ("Peer newer", "New on peer"):
                        note_label.set_label(
                            f"{remote_note.get('title') or 'Untitled'} · {status_now}\n"
                            f"{error or ''} · Source address: {source_value}")
                        note_label.remove_css_class("peer-newer")
                        note_label.remove_css_class("peer-older")
                        note_label.add_css_class("peer-older" if style_now == PEER_OLDER else "muted")
                        update_button.set_label("Hide")
                    else:
                        note_label.set_label(f"Update failed: {error or 'unknown error'} · Source address: {source_value}")
                        update_button.set_label("Update")
                        update_button.set_sensitive(True)
                    return GLib.SOURCE_REMOVE

                def row_action(_button, note_id=note["id"], row=row, update_button=action,
                               finish_update=finish):
                    if update_button.get_label() == "Hide":
                        rows.remove(row)
                        return
                    update_button.set_label("Updating…")
                    update_button.set_sensitive(False)
                    self.sync.update_note_from_peer(
                        source, note_id,
                        on_result=lambda source_value, received_id, changed, remote_note, failure:
                        GLib.idle_add(finish_update, source_value, received_id,
                                      changed, remote_note, failure))

                action.connect("clicked", row_action)
            if not active_notes:
                rows.append(Gtk.Label(label="No active notes on this peer.", xalign=0))

        dialog.connect("response", lambda *_: dialog.destroy())
        dialog.present()

    def _close_request(self, *_):
        self._cancel_save()
        self.save()
        return False


def run(store, sync, initial_peer=None):
    application = Gtk.Application(application_id="org.notering.Notering")

    def activate(app):
        window = NoteringWindow(app, store, sync)
        window.present()
        if initial_peer:
            sync.connect(initial_peer, on_result=lambda source, notes, error:
                         GLib.idle_add(window.show_peer_notes, source, notes, error))

    application.connect("activate", activate)
    return application.run([])

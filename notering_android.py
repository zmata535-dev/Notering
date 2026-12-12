"""Kivy front end used by the Android APK build."""
from __future__ import annotations

import os
import socket
from pathlib import Path

from kivy.app import App
from kivy.clock import Clock
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.popup import Popup
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput

from notering import Store, Sync, clock_header_text, utc_now


BG = (0.067, 0.075, 0.094, 1)
PANEL = (0.098, 0.11, 0.137, 1)
FIELD = (0.133, 0.149, 0.188, 1)
FG = (0.91, 0.92, 0.95, 1)
ACCENT = (0.67, 0.78, 1, 1)


class NoteringAndroidApp(App):
    title = "Notering"

    def build(self):
        self.store = Store(Path(self.user_data_dir) / "notes.sqlite3")
        self.sync = Sync(self.store)
        self.sync.on_change = lambda: Clock.schedule_once(lambda _dt: self.refresh_list())
        self.multicast_lock = None
        try:
            from jnius import autoclass

            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            Context = autoclass("android.content.Context")
            wifi = PythonActivity.mActivity.getApplicationContext().getSystemService(
                Context.WIFI_SERVICE)
            self.multicast_lock = wifi.createMulticastLock("Notering-peer-discovery")
            self.multicast_lock.setReferenceCounted(False)
            self.multicast_lock.acquire()
        except Exception:
            self.multicast_lock = None
        try:
            _, port = self.sync.listen()
            self.peer_state = f"Listening · {socket.gethostname()}:{port}"
        except OSError:
            self.peer_state = "Peer listener unavailable"
        self.selected_id = None
        self.loading_note = False
        root = BoxLayout(orientation="vertical", spacing=dp(8), padding=dp(12))
        root.canvas.before.clear()
        from kivy.graphics import Color, Rectangle
        with root.canvas.before:
            Color(*BG)
            self.bg_rect = Rectangle(pos=root.pos, size=root.size)
        root.bind(pos=self._update_bg, size=self._update_bg)

        header = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(8))
        title = Label(text="[b]Notering[/b]", markup=True, color=FG,
                      font_name="/system/fonts/DroidSansMono.ttf", halign="left")
        header.add_widget(title)
        for label, action in (("+ New", self.new_note), ("Connect", self.connect_peer),
                              ("Quit", self.quit_app)):
            button = Button(text=label, size_hint_x=None,
                            width=dp(76 if label == "Quit" else 88),
                            background_normal="", background_color=FIELD, color=FG,
                            font_name="/system/fonts/DroidSansMono.ttf")
            button.bind(on_release=lambda _button, cb=action: cb())
            header.add_widget(button)
        root.add_widget(header)

        self.clock_label = Label(text=clock_header_text("\n"), size_hint_y=None,
                                 height=dp(40), color=FG,
                                 font_name="/system/fonts/DroidSansMono.ttf",
                                 font_size=dp(12), halign="left", valign="middle")
        self.clock_label.bind(size=lambda label, size:
                              setattr(label, "text_size", (size[0], None)))
        root.add_widget(self.clock_label)
        Clock.schedule_interval(self._update_clock_header, 1)

        self.peer_label = Label(text=self.peer_state, size_hint_y=None, height=dp(25),
                                color=ACCENT, font_name="/system/fonts/DroidSansMono.ttf", halign="left")
        root.add_widget(self.peer_label)

        self.notes_box = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(4))
        self.notes_box.bind(minimum_height=self.notes_box.setter("height"))
        scroll = ScrollView(size_hint_y=None, height=dp(154), do_scroll_x=False)
        scroll.add_widget(self.notes_box)
        root.add_widget(scroll)

        self.title_input = TextInput(hint_text="Note title", multiline=False, size_hint_y=None,
                                     height=dp(48), background_normal="", background_active="",
                                     background_color=FIELD, foreground_color=FG,
                                     cursor_color=ACCENT, font_name="/system/fonts/DroidSansMono.ttf", padding=dp(10))
        self.title_input.bind(text=self.schedule_save)
        root.add_widget(self.title_input)
        self.body_input = TextInput(hint_text="Write a note…", multiline=True,
                                    background_normal="", background_active="",
                                    background_color=FIELD, foreground_color=FG,
                                    cursor_color=ACCENT, font_name="/system/fonts/DroidSansMono.ttf", padding=dp(10))
        self.body_input.bind(text=self.schedule_save)
        root.add_widget(self.body_input)
        footer = BoxLayout(size_hint_y=None, height=dp(42), spacing=dp(8))
        self.updated_label = Label(text="All timestamps UTC", color=FG,
                                   font_name="/system/fonts/DroidSansMono.ttf", halign="left")
        footer.add_widget(self.updated_label)
        self.edit_button = Button(text="Edit", size_hint_x=None, width=dp(76),
                                  background_normal="", background_color=FIELD, color=FG,
                                  font_name="/system/fonts/DroidSansMono.ttf", disabled=True)
        self.edit_button.bind(on_release=self.toggle_edit)
        footer.add_widget(self.edit_button)
        delete = Button(text="Delete", size_hint_x=None, width=dp(84),
                        background_normal="", background_color=FIELD, color=FG,
                        font_name="/system/fonts/DroidSansMono.ttf")
        delete.bind(on_release=lambda *_: self.delete_note())
        footer.add_widget(delete)
        root.add_widget(footer)
        self.refresh_list()
        return root

    def _update_clock_header(self, _dt):
        self.clock_label.text = clock_header_text("\n")
        return True

    def _update_bg(self, widget, _value):
        self.bg_rect.pos, self.bg_rect.size = widget.pos, widget.size

    def notes(self):
        return sorted((n for n in self.store.all() if not n["deleted"]),
                      key=lambda n: n["updated"], reverse=True)

    def refresh_list(self):
        self.notes_box.clear_widgets()
        notes = self.notes()
        for note in notes:
            selected = note["id"] == self.selected_id
            button = Button(text=f"{note['title'] or 'Untitled'}   ·   {note['updated'].replace('T', ' ')[:19]} UTC",
                            size_hint_y=None, height=dp(40), background_normal="",
                            background_color=ACCENT if selected else PANEL,
                            color=BG if selected else FG, halign="left",
                            font_name="/system/fonts/DroidSansMono.ttf")
            button.bind(on_release=lambda _button, item=note: self.select_note(item))
            self.notes_box.add_widget(button)
        if self.selected_id and not any(n["id"] == self.selected_id for n in notes):
            self.selected_id = None
        if not self.selected_id:
            self.editing = False
            self.loading_note = True
            self.title_input.text = ""
            self.body_input.text = ""
            self.title_input.disabled = True
            self.body_input.disabled = True
            self.title_input.readonly = True
            self.body_input.readonly = True
            self.edit_button.disabled = True
            self.edit_button.text = "Edit"
            self.updated_label.text = "Select a note"
            self.loading_note = False
        else:
            self.title_input.disabled = False
            self.body_input.disabled = False
            self.title_input.readonly = not self.editing
            self.body_input.readonly = not self.editing
            self.edit_button.disabled = False

    def select_note(self, note):
        if getattr(self, "save_event", None):
            self.save_event.cancel()
            self.save_event = None
        self.save_note()
        self.selected_id = note["id"]
        self.editing = False
        self.loading_note = True
        self.title_input.text = note["title"]
        self.body_input.text = note["body"]
        self.updated_label.text = f"Updated {note['updated']} · UTC"
        self.loading_note = False
        self.edit_button.text = "Edit"
        self.refresh_list()

    def schedule_save(self, *_):
        if self.loading_note or not self.editing:
            return
        if getattr(self, "save_event", None):
            self.save_event.cancel()
        self.save_event = Clock.schedule_once(lambda _dt: self.save_note(), 0.5)

    def save_note(self):
        if not self.selected_id or not self.editing or not hasattr(self, "title_input"):
            return
        note = next((n for n in self.store.all() if n["id"] == self.selected_id), None)
        if not note:
            return
        title = self.title_input.text.strip() or "Untitled"
        body = self.body_input.text
        if (title, body) == (note["title"], note["body"]):
            return
        note.update(title=title, body=body, updated=utc_now())
        if self.store.put(note):
            self.updated_label.text = f"Updated {note['updated']} · UTC"
            self.sync.broadcast()
            self.refresh_list()

    def toggle_edit(self, *_):
        if not self.selected_id:
            return
        if self.editing:
            if getattr(self, "save_event", None):
                self.save_event.cancel()
                self.save_event = None
            self.save_note()
            self.editing = False
            self.title_input.readonly = True
            self.body_input.readonly = True
            self.edit_button.text = "Edit"
        else:
            self.editing = True
            self.title_input.readonly = False
            self.body_input.readonly = False
            self.edit_button.text = "Done"
            self.title_input.focus = True

    def new_note(self):
        if getattr(self, "save_event", None):
            self.save_event.cancel()
            self.save_event = None
        self.save_note()
        note = self.store.create()
        self.selected_id = note["id"]
        self.editing = True
        self.loading_note = True
        self.title_input.text = note["title"]
        self.body_input.text = note["body"]
        self.updated_label.text = f"Updated {note['updated']} · UTC"
        self.loading_note = False
        self.refresh_list()
        self.edit_button.text = "Done"
        self.title_input.readonly = False
        self.body_input.readonly = False
        self.sync.broadcast()

    def delete_note(self):
        if getattr(self, "save_event", None):
            self.save_event.cancel()
            self.save_event = None
        note = next((n for n in self.store.all() if n["id"] == self.selected_id), None)
        if note:
            note.update(deleted=1, updated=utc_now())
            self.store.put(note)
            self.sync.broadcast()
        self.selected_id = None
        self.editing = False
        self.refresh_list()

    def connect_peer(self):
        layout = BoxLayout(orientation="vertical", spacing=dp(8), padding=dp(12))
        peers_box = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(4))
        peers_box.bind(minimum_height=peers_box.setter("height"))
        peer_scroll = ScrollView(size_hint_y=None, height=dp(130), do_scroll_x=False)
        peer_scroll.add_widget(peers_box)
        layout.add_widget(Label(text="Nearby peers", size_hint_y=None, height=dp(24),
                                color=FG, font_name="/system/fonts/DroidSansMono.ttf",
                                halign="left"))
        layout.add_widget(peer_scroll)
        address = TextInput(hint_text="host or host:port", multiline=False,
                            font_name="/system/fonts/DroidSansMono.ttf")
        layout.add_widget(address)
        button = Button(text="Connect", size_hint_y=None, height=dp(44),
                        font_name="/system/fonts/DroidSansMono.ttf")
        popup = Popup(title="Connect peer", content=layout, size_hint=(0.9, None), height=dp(340))

        def connect_address(peer):
            self.sync.connect(peer)
            self.peer_label.text = f"Connecting to {peer} · TCP"
            popup.dismiss()

        def refresh_peers(_dt=0):
            if not popup.parent:
                return False
            peers_box.clear_widgets()
            found = self.sync.discovered_peers()
            if not found:
                peers_box.add_widget(Label(
                    text="Searching for Notering peers…", size_hint_y=None, height=dp(34),
                    color=FG, font_name="/system/fonts/DroidSansMono.ttf", halign="left"))
            for peer in found:
                peer_address = f"{peer['host']}:{peer['port']}"
                peer_button = Button(
                    text=f"{peer['name']} · {peer_address}", size_hint_y=None, height=dp(40),
                    background_normal="", background_color=FIELD, color=FG,
                    font_name="/system/fonts/DroidSansMono.ttf")
                peer_button.bind(on_release=lambda _button, addr=peer_address:
                                 connect_address(addr))
                peers_box.add_widget(peer_button)
            return True

        def connect_manual(*_):
            peer = address.text.strip()
            if peer:
                connect_address(peer)

        def stop_refresh(*_):
            refresh_event.cancel()

        button.bind(on_release=connect_manual)
        popup.bind(on_dismiss=stop_refresh)
        layout.add_widget(button)
        popup.open()
        refresh_peers()
        refresh_event = Clock.schedule_interval(refresh_peers, 2)

    def quit_app(self):
        self.stop()

    def on_stop(self):
        if getattr(self, "save_event", None):
            self.save_event.cancel()
            self.save_event = None
        self.save_note()
        if self.multicast_lock:
            try:
                self.multicast_lock.release()
            except Exception:
                pass


if __name__ == "__main__":
    NoteringAndroidApp().run()

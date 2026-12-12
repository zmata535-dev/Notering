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
        try:
            _, port = self.sync.listen()
            self.peer_state = f"Listening · {socket.gethostname()}:{port}"
        except OSError:
            self.peer_state = "Peer listener unavailable"
        self.selected_id = None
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
        for label, action in (("+ New", self.new_note), ("Connect", self.connect_peer)):
            button = Button(text=label, size_hint_x=None, width=dp(92),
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
            button = Button(text=f"{note['title'] or 'Untitled'}   ·   {note['updated'][:16]} UTC",
                            size_hint_y=None, height=dp(40), background_normal="",
                            background_color=ACCENT if selected else PANEL,
                            color=BG if selected else FG, halign="left",
                            font_name="/system/fonts/DroidSansMono.ttf")
            button.bind(on_release=lambda _button, item=note: self.select_note(item))
            self.notes_box.add_widget(button)
        if self.selected_id and not any(n["id"] == self.selected_id for n in notes):
            self.selected_id = None
        if not self.selected_id and notes:
            self.select_note(notes[0])

    def select_note(self, note):
        self.save_note()
        self.selected_id = note["id"]
        self.title_input.text = note["title"]
        self.body_input.text = note["body"]
        self.updated_label.text = f"Updated {note['updated']} · UTC"
        self.refresh_list()

    def schedule_save(self, *_):
        if getattr(self, "save_event", None):
            self.save_event.cancel()
        self.save_event = Clock.schedule_once(lambda _dt: self.save_note(), 0.5)

    def save_note(self):
        if not self.selected_id or not hasattr(self, "title_input"):
            return
        note = next((n for n in self.store.all() if n["id"] == self.selected_id), None)
        if not note:
            return
        note.update(title=self.title_input.text.strip() or "Untitled",
                    body=self.body_input.text, updated=utc_now())
        self.store.put(note)
        self.updated_label.text = f"Updated {note['updated']} · UTC"
        self.sync.broadcast()

    def new_note(self):
        self.save_note()
        note = self.store.create()
        self.selected_id = note["id"]
        self.refresh_list()
        self.sync.broadcast()

    def delete_note(self):
        note = next((n for n in self.store.all() if n["id"] == self.selected_id), None)
        if note:
            note.update(deleted=1, updated=utc_now())
            self.store.put(note)
            self.sync.broadcast()
        self.selected_id = None
        self.refresh_list()

    def connect_peer(self):
        layout = BoxLayout(orientation="vertical", spacing=dp(8), padding=dp(12))
        address = TextInput(hint_text="host or host:port", multiline=False,
                            font_name="/system/fonts/DroidSansMono.ttf")
        layout.add_widget(address)
        button = Button(text="Connect", size_hint_y=None, height=dp(44),
                        font_name="/system/fonts/DroidSansMono.ttf")
        popup = Popup(title="Connect peer", content=layout, size_hint=(0.9, None), height=dp(170))
        def connect(*_):
            if address.text.strip():
                self.sync.connect(address.text.strip())
                self.peer_label.text = f"Connecting to {address.text.strip()} · TCP 47473"
            popup.dismiss()
        button.bind(on_release=connect)
        layout.add_widget(button)
        popup.open()


if __name__ == "__main__":
    NoteringAndroidApp().run()

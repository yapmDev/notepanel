import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gtk, Gdk, Pango
import settings as settings_mod


def add_classes(widget: Gtk.Widget, *classes: str) -> Gtk.Widget:
    """Put style classes on `widget` and hand it back, so a widget can be built
    and styled in one expression. The classes are base.css's `ds-` components;
    a widget keeps set_name() only for a layout rule of this app's own."""
    for css_class in classes:
        widget.add_css_class(css_class)
    return widget


def _title_row(note: dict, *actions: Gtk.Widget, show_tag: bool = True) -> Gtk.Box:
    """`tag : Title              [action]` — the tag is never shown inside the
    note itself, so the list is the only place it's visible.

    The tag leads the line at its natural width and the title takes whatever is
    left, so the titles start at a different x on every row; giving the tag a
    fixed `set_width_chars` would turn that ragged edge into a real column at
    the cost of wasting width on short tags. An untagged note simply has no
    prefix and starts at the row's left edge.

    `show_tag` drops the prefix entirely: with a tag filter active every visible
    row carries the same one, so the prefix would repeat down the whole list
    without telling the reader anything the dropdown isn't already showing.

    Actions sit at the far end of this line, which is what the tag moving to
    the front frees up.
    """
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)

    if show_tag and note.get("tag"):
        # The colon rides on the tag's own label rather than a separator widget
        # of its own — it belongs to the prefix and takes the prefix's colour.
        tag = Gtk.Label(label=f"{note['tag']} :", xalign=0)
        add_classes(tag, "ds-text-accent", "ds-strong")
        tag.set_valign(Gtk.Align.BASELINE_CENTER)
        tag.set_ellipsize(Pango.EllipsizeMode.END)
        tag.set_max_width_chars(14)
        box.append(tag)

    title = Gtk.Label(label=note["title"], xalign=0)
    add_classes(title, "ds-strong")
    title.set_valign(Gtk.Align.BASELINE_CENTER)
    title.set_ellipsize(Pango.EllipsizeMode.END)
    title.set_hexpand(True)
    box.append(title)

    for action in actions:
        action.set_valign(Gtk.Align.CENTER)
        box.append(action)

    return box


def _preview_row(note: dict, *actions: Gtk.Widget, lines: int = 2) -> Gtk.Box:
    """The row's second line: up to `lines` lines of body preview, with any
    actions passed here pinned to its right.

    A note with an empty body gets no label at all (an empty one would still
    claim a line's height); actions then sit alone on this line, which keeps
    them in the same place on every row.
    """
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)

    if note["preview"]:
        preview = Gtk.Label(label=note["preview"], xalign=0)
        add_classes(preview, "ds-caption", "ds-text-muted")
        # set_lines() only takes effect with wrapping on and an ellipsize mode
        # set; without both, the label falls back to a single unbounded line.
        preview.set_wrap(True)
        preview.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        preview.set_lines(lines)
        preview.set_ellipsize(Pango.EllipsizeMode.END)
        preview.set_valign(Gtk.Align.START)
        # A wrapping label asks for its whole text on one line as its natural
        # width; one character asked for, it wraps to whatever it is given.
        preview.set_max_width_chars(1)
        preview.set_hexpand(True)
        box.append(preview)
    else:
        # Keeps the actions at the right end with no preview to push them.
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        box.append(spacer)

    for action in actions:
        action.set_valign(Gtk.Align.CENTER)
        box.append(action)

    return box


def _icon_button(icon_name: str, *classes: str) -> Gtk.Button:
    return add_classes(Gtk.Button.new_from_icon_name(icon_name), *classes)


def _on_hover(widget: Gtk.Widget, on_hover):
    """Call `on_hover(True)` when the pointer enters `widget` and
    `on_hover(False)` when it leaves. GTK4 crossing events are about the
    widget and everything inside it: moving onto a button within is not a
    leave."""
    motion = Gtk.EventControllerMotion()
    motion.connect("enter", lambda *_: on_hover(True))
    motion.connect("leave", lambda *_: on_hover(False))
    widget.add_controller(motion)


class NoteRow(Gtk.ListBoxRow):
    def __init__(self, note: dict, on_delete, show_tag: bool = True):
        super().__init__()
        self.note = note
        add_classes(self, "ds-card", "note-row")

        row_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        row_box.set_margin_top(2)
        row_box.set_margin_bottom(2)

        # A frameless label, not a chip: a bordered control on the title line
        # would read as part of the note's own content.
        self.remove_btn = add_classes(
            Gtk.Button(label="Remove"), "ds-button-bare", "ds-text-destructive", "ds-strong"
        )
        self.remove_btn.connect("clicked", lambda _: on_delete(note["path"]))
        self.remove_btn.set_visible(False)

        row_box.append(_title_row(note, self.remove_btn, show_tag=show_tag))
        row_box.append(_preview_row(note))

        self.set_child(row_box)
        _on_hover(self, self.remove_btn.set_visible)


class _Card(Gtk.Box):
    """What a grid card is, before it is a note's or a trashed note's.

    Not a GtkFlowBoxChild, because a flow box gives every cell in a line the
    height of the tallest one — an empty note next to a long one leaves the
    hole the grid is meant not to have. Cards are dealt into plain column
    boxes instead (panel._layout_grid), so the widget has to bring for itself
    what a cell container would have given it: the click (and Enter) that
    opens the note, which a flow box would have delivered as
    `child-activated`.

    The body preview gets six lines here against the row's two: a cell is a
    fraction of the panel's width, so a line of it holds a fraction of the
    text, and with heights free to differ there is no cost to a long note
    taking the room it needs.
    """

    PREVIEW_LINES = 6

    def __init__(self, note: dict, on_open):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.note = note
        self._on_open = on_open
        add_classes(self, "ds-card", "note-card")
        # The card is the painted surface and the target in one. A list row is
        # activated by a single click and answers Enter once focused; a card
        # has to arrange both for itself.
        self.set_focusable(True)
        click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
        click.connect("released", self._on_click)
        self.add_controller(click)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key_press)
        self.add_controller(keys)
        focus = Gtk.EventControllerFocus()
        focus.connect("enter", lambda *_: self.add_css_class("focused"))
        focus.connect("leave", lambda *_: self.remove_css_class("focused"))
        self.add_controller(focus)

    def _fill(self, *actions: Gtk.Widget, show_tag: bool = True):
        """Pack the two stacked lines, with `actions` at the end of the first."""
        self.append(_title_row(self.note, *actions, show_tag=show_tag))
        self.append(_preview_row(self.note, lines=self.PREVIEW_LINES))

    def _on_click(self, gesture, _n_press, x, y):
        # A click on one of the card's buttons is that button's, not the card's.
        target = self.pick(x, y, Gtk.PickFlags.DEFAULT)
        while target is not None and target is not self:
            if isinstance(target, Gtk.Button):
                return
            target = target.get_parent()
        self._on_open(self.note)

    def _on_key_press(self, _controller, keyval, _keycode, _state):
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space):
            self._on_open(self.note)
            return True
        return False


class NoteCard(_Card):
    """NoteRow's grid counterpart: the same note, as a card only as tall as
    its own text, with the same remove revealed by the pointer.

    Remove is an icon here rather than the row's "Remove" label: it shares the
    title line with a title that has half the width to be read in.
    """

    def __init__(self, note: dict, on_delete, on_open, show_tag: bool = True):
        super().__init__(note, on_open)
        self._on_delete = on_delete

        self.remove_btn = _icon_button(
            "edit-delete-symbolic", "ds-button-bare", "ds-text-destructive", "ds-strong"
        )
        self.remove_btn.set_tooltip_text("Remove")
        self.remove_btn.connect("clicked", self._on_remove_clicked)

        self._fill(self.remove_btn, show_tag=show_tag)
        _on_hover(self, self._set_hovering)
        # The button keeps its place whether it is up or not, and only its
        # paint comes and goes. Showing and hiding it would re-request the
        # card's size, and in a grid that means re-measuring a whole column of
        # wrapped previews on every crossing. Opacity costs nothing but the
        # pixels.
        self._set_hovering(False)

    def _on_remove_clicked(self, _button):
        # The button holds its place while transparent, so a click can only
        # land on it with the pointer over the card — which is when it is up.
        # This covers the gap: a press that arrives between leaving and
        # repainting.
        if self.remove_btn.get_opacity():
            self._on_delete(self.note["path"])

    def _set_hovering(self, hovering: bool):
        self.remove_btn.set_opacity(1 if hovering else 0)


class TrashCard(_Card):
    """TrashRow's grid counterpart, and NoteCard's trashed one.

    No hover to it: its two actions are permanent, the way they are in the
    trash row, a trashed note being nothing but those two decisions.

    The tag prefix always shows, as it does in the trash row: the trash has no
    filter of its own, so there is no dropdown already saying what it says.
    """

    def __init__(self, note: dict, on_restore, on_delete_permanent, on_open):
        super().__init__(note, on_open)

        btn_restore = Gtk.Button(label="↩")
        add_classes(btn_restore, "ds-chip")
        btn_restore.set_tooltip_text("Restore")
        btn_restore.connect("clicked", lambda _: on_restore(note["path"]))

        btn_del = _icon_button("edit-delete-symbolic", "ds-chip", "ds-chip-destructive")
        btn_del.set_tooltip_text("Delete permanently")
        btn_del.connect("clicked", lambda _: on_delete_permanent(note["path"]))

        self._fill(btn_restore, btn_del)


class TrashRow(Gtk.ListBoxRow):
    def __init__(self, note: dict, on_restore, on_delete_permanent):
        super().__init__()
        self.note = note
        add_classes(self, "ds-card", "note-row")

        row_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        row_box.set_margin_top(2)
        row_box.set_margin_bottom(2)

        btn_restore = Gtk.Button(label="↩")
        add_classes(btn_restore, "ds-chip")
        btn_restore.set_tooltip_text("Restore")
        btn_restore.connect("clicked", lambda _: on_restore(note["path"]))

        btn_del = _icon_button("edit-delete-symbolic", "ds-chip", "ds-chip-destructive")
        btn_del.set_tooltip_text("Delete permanently")
        btn_del.connect("clicked", lambda _: on_delete_permanent(note["path"]))

        row_box.append(_title_row(note))
        row_box.append(_preview_row(note, btn_restore, btn_del))

        self.set_child(row_box)


class SettingsDialog(Adw.Window):
    def __init__(self, parent, on_change, on_reset_size=None):
        # A normal window with the default decoration, which carries the
        # title; transient for the panel so the Shell keeps it on top of it.
        super().__init__(transient_for=parent, title="Panel settings")
        self._on_change_cb = on_change
        self._on_reset_size_cb = on_reset_size
        self.set_resizable(False)
        # Any size request lifts Adw.Window's default minimum (360×200), so
        # the dialog is as big as its content, as it was as a Gtk.Window.
        self.set_size_request(-1, 1)

        self._prefs = settings_mod.load_settings()
        self._build_ui()
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._on_key_press)
        self.add_controller(keys)

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root.set_name("settings-body")

        width_label = Gtk.Label(label="Width (%)", xalign=0)
        add_classes(width_label, "ds-text-secondary")
        self.width_spin = Gtk.SpinButton.new_with_range(1, 100, 1)
        self.width_spin.set_value(self._prefs["width_percent"])
        self._wire_spin(self.width_spin, "width_percent")

        height_label = Gtk.Label(label="Height (%)", xalign=0)
        add_classes(height_label, "ds-text-secondary")
        self.height_spin = Gtk.SpinButton.new_with_range(1, 100, 1)
        self.height_spin.set_value(self._prefs["height_percent"])
        self._wire_spin(self.height_spin, "height_percent")

        remember_label = Gtk.Label(label="Reopen last note (min)", xalign=0)
        add_classes(remember_label, "ds-text-secondary")
        self.remember_spin = Gtk.SpinButton.new_with_range(
            0, settings_mod.MAX_REMEMBER_NOTE_MINUTES, 1
        )
        self.remember_spin.set_value(self._prefs["remember_note_minutes"])
        self._wire_spin(self.remember_spin, "remember_note_minutes")

        remember_hint = Gtk.Label(
            label="Reopening the panel jumps back into the last note if it was\n"
                  "used within this window. 0 always opens the notes list.",
            xalign=0,
        )
        add_classes(remember_hint, "ds-caption", "ds-text-muted")

        grid = Gtk.Grid(row_spacing=8, column_spacing=12)
        grid.attach(width_label, 0, 0, 1, 1)
        grid.attach(self.width_spin, 1, 0, 1, 1)
        grid.attach(height_label, 0, 1, 1, 1)
        grid.attach(self.height_spin, 1, 1, 1, 1)
        grid.attach(remember_label, 0, 2, 1, 1)
        grid.attach(self.remember_spin, 1, 2, 1, 1)
        grid.attach(remember_hint, 0, 3, 2, 1)
        root.append(grid)

        self.hide_on_focus_out_check = Gtk.CheckButton(label="Hide panel when it loses focus")
        self.hide_on_focus_out_check.set_active(self._prefs["hide_on_focus_out"])
        self.hide_on_focus_out_check.connect("toggled", self._on_hide_on_focus_out_toggled)
        root.append(self.hide_on_focus_out_check)

        btn_reset_size = Gtk.Button(label="Reset size to default")
        add_classes(btn_reset_size, "ds-button")
        btn_reset_size.connect("clicked", self._on_reset_size)
        root.append(btn_reset_size)

        # The frame Lyra has: a flat header bar on the window's own ground, no
        # separator line under it — what Adw.ToolbarView gives by default.
        toolbar = Adw.ToolbarView(content=root)
        toolbar.add_top_bar(Adw.HeaderBar())
        self.set_content(toolbar)

    def _on_key_press(self, _controller, keyval, _keycode, _state):
        if keyval == Gdk.KEY_Escape:
            self.destroy()
            return True
        return False

    def _apply_setting(self, key, value):
        new_settings = {**settings_mod.load_settings(), key: value}
        settings_mod.save_settings(new_settings)
        if self._on_change_cb:
            self._on_change_cb(new_settings, key)

    def _wire_spin(self, spin, key):
        # Steppers (+/-, scroll, Up/Down keys) are single discrete edits and
        # apply live. Typing free text is not: intermediate keystrokes (e.g.
        # "5" while typing "50") shouldn't take effect mid-edit, so those only
        # commit on Enter or when the field loses focus.
        state = {"editing": False}

        def commit():
            if state["editing"]:
                state["editing"] = False
                spin.update()
                self._apply_setting(key, int(spin.get_value()))

        def on_key_press(_controller, keyval, _keycode, _state):
            stepper_keys = (
                Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_Page_Up, Gdk.KEY_Page_Down,
                Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab, Gdk.KEY_Escape,
                Gdk.KEY_Return, Gdk.KEY_KP_Enter,
            )
            if keyval not in stepper_keys:
                state["editing"] = True
            return False

        def on_value_changed(widget):
            if not state["editing"]:
                self._apply_setting(key, int(widget.get_value()))

        # Capture: the spin button's own text takes the keys otherwise.
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", on_key_press)
        spin.add_controller(keys)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda *_: commit())
        spin.add_controller(focus)
        spin.connect("value-changed", on_value_changed)
        spin.connect("activate", lambda _w: commit())

    def _on_hide_on_focus_out_toggled(self, check):
        self._apply_setting("hide_on_focus_out", check.get_active())

    def _on_reset_size(self, _btn):
        if self._on_reset_size_cb:
            self._on_reset_size_cb()
        self._prefs = settings_mod.load_settings()
        self.width_spin.set_value(self._prefs["width_percent"])
        self.height_spin.set_value(self._prefs["height_percent"])

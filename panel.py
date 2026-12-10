import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gtk, Gdk, Gio, GLib, GObject
from pathlib import Path
import time
import notes as notes_mod
import preview as preview_mod
import geometry as geometry_mod
import settings as settings_mod
from widgets import NoteRow, NoteCard, TrashRow, TrashCard, SettingsDialog, add_classes

# Ids for the two tag-filter entries that aren't tags themselves. Uppercase is
# what keeps them from colliding with a real tag: notes.normalize_tag()
# lowercases every tag, so neither can ever be one. (A NUL-prefixed sentinel
# would look safer and isn't — GTK truncates ids at the first NUL, collapsing
# both of these to the same empty string.)
_TAG_ALL = "ALL"
_TAG_NONE = "NONE"

# What the editor's tag combo shows for a note with no tag. Only ever text on
# screen: it maps back to "" on save, so an untagged note stays in the one
# untagged group (_TAG_NONE) instead of spawning a real tag that reads the same.
_UNTAGGED_TEXT = "untagged"

# Columns in the grid view — a fixed two, not a count derived from the
# panel's width: the panel is a narrow side panel, and a third column makes
# each card too thin for the title line it has to carry.
_GRID_COLS = 2


def _default_note_title() -> str:
    """The title a new note carries until it's edited."""
    return time.strftime("New Note Title %Y-%m-%d %H:%M:%S")


class NotesPanel(Adw.Window):
    def __init__(self):
        super().__init__()
        self.set_title("Notes")
        self.set_decorated(True)
        self.set_resizable(True)

        self._current_path: Path | None = None
        # The untouched default title of a new note, if that's what the entry
        # still holds — an empty note under it is not worth a file yet.
        self._default_title: str | None = None
        self._save_timeout: int | None = None
        self._notes: list[dict] = []
        self._hidden_at: float = 0.0
        self._focus_lost_at: float = 0.0
        self._hide_timeout: int | None = None
        self._trash_mode = False
        # "list" or "grid" — the shape both note lists are shown in, the
        # trash included, remembered across restarts.
        self._notes_view = settings_mod.load_settings()["notes_view"]
        # Set when a save changed the notes while the editor was up, i.e.
        # while the list was nobody's business to rebuild.
        self._list_dirty = False
        # Grid state: the cards in note order and the column boxes they are
        # dealt into, both rebuilt from scratch on every refresh.
        self._grid_cards: list = []
        self._grid_columns: list = []
        # None = every tag, "" = only untagged, otherwise that one tag.
        self._tag_filter: str | None = None
        self._tag_filter_items: list[tuple[str, int]] = []
        # The dropdown's rows, as filter ids (_TAG_ALL, _TAG_NONE or a tag),
        # in the order the model lists their labels.
        self._tag_filter_ids: list[str] = []
        self._tag_choices: list[str] = []
        self._suppress_tag_filter = False
        self._suppress_meta_save = False

        self._load_css()
        self._build_ui()
        self._refresh_notes()
        self._restore_last_note()
        self._apply_size()

        # Capture phase: the window sees a key before the focused widget, as
        # GTK3's key-press-event on the toplevel did — Escape has to reach the
        # back navigation even from inside a search entry.
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key_press)
        self.add_controller(keys)
        self.connect("close-request", self._on_close_request)
        self.connect("notify::is-active", self._on_active_changed)

    def _load_css(self):
        # style.css @imports base.css, the design system, so one provider
        # carries both in a fixed cascade order.
        css_path = Path(__file__).parent / "style.css"
        provider = Gtk.CssProvider()
        provider.load_from_path(str(css_path))
        Gtk.StyleContext.add_provider_for_display(
            Gdk.Display.get_default(),
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _build_ui(self):
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        # The search row and the bottom bar belong to the list view only, and
        # are hidden while the editor is up.
        search_box = Gtk.CenterBox()
        search_box.set_name("toolbar")
        add_classes(search_box, "ds-bar")
        self.search_box = search_box
        self.search = Gtk.SearchEntry()
        self.search.set_name("search-entry")
        add_classes(self.search, "ds-entry")
        self.search.set_placeholder_text("Search notes...")
        self.search.set_halign(Gtk.Align.FILL)
        self.search.connect("search-changed", self._on_search)
        search_box.set_center_widget(self.search)

        # Sits in the search row, left of the (centered) entry. Rebuilt from
        # the tags actually in use — see _sync_tag_filter().
        self.tag_filter = Gtk.DropDown.new_from_strings([])
        add_classes(self.tag_filter, "ds-combo", "ds-caption")
        self.tag_filter.set_tooltip_text("Filter by tag")
        self.tag_filter.set_valign(Gtk.Align.CENTER)
        self.tag_filter.connect("notify::selected", self._on_tag_filter_changed)
        search_box.set_start_widget(self.tag_filter)

        # Holds the far-right slot of the search row, past the status count.
        # It belongs with the tag filter at the other end rather than in the
        # bottom bar: both say how the list below is shown, and neither is an
        # action on a note. The row is hidden in the editor, which is also
        # exactly where the toggle has nothing to shape — and it stays live in
        # the trash, where the search and the filter beside it go insensitive.
        self.btn_view_toggle = Gtk.Button()
        add_classes(self.btn_view_toggle, "ds-button", "ds-button-icon")
        self.btn_view_toggle.set_valign(Gtk.Align.CENTER)
        self.btn_view_toggle.connect("clicked", self._on_toggle_notes_view)
        self._sync_view_toggle()

        # Sits in the search row between the (centered) entry and the view
        # toggle, and centers itself in whatever that gap turns out to be: it
        # takes the leftover space of the row (expand) and centers its text in
        # it (xalign), so the count keeps its own place as the panel is
        # resized instead of hugging the button or the entry. Shown only when
        # the list has results.
        self.status_label = Gtk.Label(label="", xalign=0.5)
        self.status_label.set_name("status-label")
        add_classes(self.status_label, "ds-caption", "ds-text-muted")
        self.status_label.set_hexpand(True)
        self.status_label.set_visible(False)
        search_end = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        search_end.set_hexpand(True)
        search_end.append(self.status_label)
        search_end.append(self.btn_view_toggle)
        search_box.set_end_widget(search_end)

        list_scroll = Gtk.ScrolledWindow()
        list_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        list_scroll.set_vexpand(True)

        self.list_box = Gtk.ListBox()
        add_classes(self.list_box, "ds-transparent")
        self.list_box.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.list_box.connect("row-activated", self._on_row_activated)
        list_scroll.set_child(self.list_box)

        grid_scroll = Gtk.ScrolledWindow()
        add_classes(grid_scroll, "ds-transparent")
        grid_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        grid_scroll.set_vexpand(True)
        # The width each card is measured against when the cards are dealt.
        self.grid_scroll = grid_scroll

        # Staggered grid: a row of equal-width columns, each a plain vertical
        # box of cards. Not a GtkFlowBox — that gives every cell in a line the
        # height of the tallest, so one long note leaves a hole under every
        # short one beside it. Cards go into whichever column is shortest so
        # far (_layout_grid), which is the whole of the masonry.
        self.grid_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.grid_box.set_name("note-grid")
        add_classes(self.grid_box, "ds-transparent")
        self.grid_box.set_homogeneous(True)
        self.grid_box.set_valign(Gtk.Align.START)
        grid_scroll.set_child(self.grid_box)

        # The two shapes of the same notes list. A stack rather than one
        # container repacked in place: each keeps its own scroll position, and
        # switching costs nothing but a page change plus a repopulate of the
        # page being switched to.
        self.list_stack = Gtk.Stack()
        self.list_stack.add_named(list_scroll, "list")
        self.list_stack.add_named(grid_scroll, "grid")

        editor_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        add_classes(editor_box, "ds-view")
        editor_box.set_vexpand(True)

        # The editor's own actions live in the shared bottom bar (built below),
        # next to the same "← Back" button the trash uses.
        self.btn_copy = Gtk.Button.new_from_icon_name("edit-copy-symbolic")
        add_classes(self.btn_copy, "ds-button", "ds-button-icon")
        self.btn_copy.set_tooltip_text("Copy")
        self.btn_copy.connect("clicked", self._on_copy)

        self.btn_select_all = Gtk.Button.new_from_icon_name("edit-select-all-symbolic")
        add_classes(self.btn_select_all, "ds-button", "ds-button-icon")
        self.btn_select_all.set_tooltip_text("Select all")
        self.btn_select_all.connect("clicked", self._on_select_all)

        self.btn_find = Gtk.Button.new_from_icon_name("edit-find-symbolic")
        add_classes(self.btn_find, "ds-button", "ds-button-icon")
        self.btn_find.set_tooltip_text("Find in note")
        self.btn_find.connect("clicked", self._on_toggle_find)

        self._preview_mode = False
        self.btn_preview = Gtk.Button.new_from_icon_name("view-reveal-symbolic")
        add_classes(self.btn_preview, "ds-button", "ds-button-icon")
        self.btn_preview.set_tooltip_text("Preview")
        self.btn_preview.connect("clicked", self._on_toggle_preview)

        find_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        find_bar.set_name("find-bar")
        add_classes(find_bar, "ds-bar", "ds-divider-top")

        self.find_entry = Gtk.SearchEntry()
        self.find_entry.set_name("find-entry")
        add_classes(self.find_entry, "ds-entry")
        self.find_entry.set_placeholder_text("Find in note...")
        self.find_entry.set_hexpand(True)
        self.find_entry.connect("search-changed", self._on_find_changed)
        self.find_entry.connect("activate", self._on_find_next)
        # Capture: the entry's own text would take Shift+Enter as activate.
        find_keys = Gtk.EventControllerKey()
        find_keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        find_keys.connect("key-pressed", self._on_find_key_press)
        self.find_entry.add_controller(find_keys)

        self.find_count_label = Gtk.Label(label="", xalign=0)
        self.find_count_label.set_name("find-count")
        add_classes(self.find_count_label, "ds-caption", "ds-text-muted")

        btn_find_prev = Gtk.Button.new_from_icon_name("go-up-symbolic")
        add_classes(btn_find_prev, "ds-button", "ds-button-icon")
        btn_find_prev.set_tooltip_text("Previous match")
        btn_find_prev.connect("clicked", self._on_find_prev)

        btn_find_next = Gtk.Button.new_from_icon_name("go-down-symbolic")
        add_classes(btn_find_next, "ds-button", "ds-button-icon")
        btn_find_next.set_tooltip_text("Next match")
        btn_find_next.connect("clicked", self._on_find_next)

        btn_find_close = Gtk.Button.new_from_icon_name("window-close-symbolic")
        add_classes(btn_find_close, "ds-button", "ds-button-icon")
        btn_find_close.set_tooltip_text("Close")
        btn_find_close.connect("clicked", self._on_toggle_find)

        for widget in (self.find_entry, self.find_count_label,
                       btn_find_prev, btn_find_next, btn_find_close):
            find_bar.append(widget)

        self.find_revealer = Gtk.Revealer()
        # Slides up from the bottom of the editor, right above the bar holding
        # the button that opened it.
        self.find_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        self.find_revealer.set_reveal_child(False)
        self.find_revealer.set_child(find_bar)

        self._find_matches: list[tuple[int, int]] = []
        self._find_index = -1

        self.editor_stack = Gtk.Stack()
        self.editor_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.editor_stack.set_transition_duration(120)
        self.editor_stack.set_vexpand(True)

        text_scroll = Gtk.ScrolledWindow()
        add_classes(text_scroll, "ds-transparent")
        text_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        text_scroll.set_vexpand(True)

        self.text_view = Gtk.TextView()
        self.text_view.set_name("editor-text")
        add_classes(self.text_view, "ds-text-view")
        self.text_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        text_buf = self.text_view.get_buffer()
        text_buf.connect("changed", self._on_content_changed)
        # Undo is the buffer's own (Ctrl+Z / Ctrl+Shift+Z in the text view);
        # every programmatic fill goes through _set_body, which makes it
        # irreversible so one note's history never leaks into the next.
        text_buf.set_enable_undo(True)
        # Colours come from the theme (base.css's highlight tokens) and are
        # re-read on every search: a text tag is not a CSS node, so nothing
        # would restyle it on its own.
        self.find_tag = text_buf.create_tag("find-match")
        self.find_tag_current = text_buf.create_tag("find-match-current")
        self._sync_find_colors()
        text_scroll.set_child(self.text_view)

        # The preview's WebView is built on demand (_render_preview) and torn
        # down again (_drop_preview): WebKit's helper processes are most of
        # this long-lived process's memory, and they're only needed while a
        # preview is actually on screen.
        self.web_view = None

        self.editor_stack.add_named(text_scroll, "editor")
        self.editor_stack.set_visible_child_name("editor")

        # The note's title and tag live here, not in the buffer: the file
        # still stores them on its first line ("Title :: tag"), but the editor
        # shows only the body, so this row is the only place to edit them.
        # Hidden over the preview, which renders the title as its own H1.
        meta_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        meta_row.set_name("meta-row")
        add_classes(meta_row, "ds-view")
        self.meta_row = meta_row

        self.title_entry = Gtk.Entry()
        add_classes(self.title_entry, "ds-inline-entry", "ds-title")
        self.title_entry.set_placeholder_text("Title")
        self.title_entry.set_hexpand(True)
        self.title_entry.connect("activate", self._on_title_activate)
        self._on_focus_leave(self.title_entry, self._on_meta_focus_out)

        # The tag: an entry to type one, and an arrow whose menu offers the
        # tags already in use (_sync_tag_choices) — an entry-with-a-list, in
        # the spirit of GTK3's combo with an entry, which GTK4 deprecated.
        self.tag_combo = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.tag_combo.set_name("meta-tag")
        add_classes(self.tag_combo, "ds-inline-combo")
        self.tag_entry = Gtk.Entry()
        add_classes(self.tag_entry, "ds-inline-entry", "ds-caption")
        self.tag_entry.set_placeholder_text("tag")
        self.tag_entry.set_width_chars(10)
        self.tag_entry.connect("activate", self._on_tag_activate)
        self._on_focus_leave(self.tag_entry, self._on_meta_focus_out)
        self.tag_menu_button = Gtk.MenuButton()
        self.tag_menu_button.set_has_frame(False)
        self.tag_menu_button.set_tooltip_text("Tags in use")
        self.tag_combo.append(self.tag_entry)
        self.tag_combo.append(self.tag_menu_button)
        pick_tag = Gio.SimpleAction.new("pick-tag", GLib.VariantType.new("s"))
        pick_tag.connect("activate", self._on_tag_picked)
        actions = Gio.SimpleActionGroup()
        actions.add_action(pick_tag)
        self.insert_action_group("panel", actions)

        meta_row.append(self.title_entry)
        meta_row.append(self.tag_combo)

        editor_box.append(meta_row)
        editor_box.append(self.editor_stack)
        editor_box.append(self.find_revealer)

        # The list and the editor are separate destinations, not panes sharing
        # the panel's height: only one is on screen at a time.
        self.main_stack = Gtk.Stack()
        self.main_stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        self.main_stack.set_transition_duration(120)
        self.main_stack.set_vexpand(True)
        # A stack sizes itself to the largest of all its pages by default,
        # which means measuring the notes list (every card's text wrapped)
        # while the editor is the one on screen. Nothing here needs that: the
        # window's size comes from geometry.py and both pages expand into it.
        self.main_stack.set_hhomogeneous(False)
        self.main_stack.set_vhomogeneous(False)
        self.main_stack.add_named(self.list_stack, "list")
        self.main_stack.add_named(editor_box, "editor")
        self.main_stack.set_visible_child_name("list")

        # bottom bar — the single navigation surface: the same "← Back" button
        # for every nested destination (trash, editor), plus that destination's
        # own actions. Membership per mode is decided by _update_bottom_bar().
        bottom_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        bottom_bar.set_name("bottom-bar")
        add_classes(bottom_bar, "ds-bar", "ds-divider-top")
        self.bottom_bar = bottom_bar

        self.btn_new = Gtk.Button(label="+ New note")
        self.btn_new.set_name("btn-new")
        add_classes(self.btn_new, "ds-button", "ds-button-accent")
        self.btn_new.connect("clicked", self._on_new_note)

        self.btn_open_trash = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        add_classes(self.btn_open_trash, "ds-button", "ds-button-icon")
        self.btn_open_trash.set_tooltip_text("Trash")
        self.btn_open_trash.connect("clicked", self._on_open_trash)

        self.btn_settings = Gtk.Button.new_from_icon_name("emblem-system-symbolic")
        add_classes(self.btn_settings, "ds-button", "ds-button-icon")
        self.btn_settings.set_tooltip_text("Settings")
        self.btn_settings.connect("clicked", self._on_open_settings)

        self.btn_back = Gtk.Button(label="← Back")
        add_classes(self.btn_back, "ds-button")
        self.btn_back.connect("clicked", self._on_back)

        self.btn_empty_trash = Gtk.Button(label="Empty trash")
        add_classes(self.btn_empty_trash, "ds-button", "ds-button-destructive")
        self.btn_empty_trash.connect("clicked", self._on_empty_trash)

        # Separates the one control that never changes (settings) from the
        # actions of whichever view is up.
        bar_separator = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        bar_separator.set_name("bar-separator")
        add_classes(bar_separator, "ds-separator")

        self.btn_new.set_hexpand(True)
        # Takes the room the new-note button leaves when it isn't there, so the
        # end group keeps its place at the right (_update_bottom_bar).
        self._bar_spacer = Gtk.Box()
        self._bar_spacer.set_hexpand(True)
        # Left to right: back, new note (or the spacer), then the current
        # view's own actions (only one view's buttons are visible at a time),
        # the separator, and settings in the far-right slot of every view.
        for widget in (self.btn_back, self.btn_new, self._bar_spacer,
                       self.btn_open_trash, self.btn_empty_trash,
                       self.btn_copy, self.btn_select_all, self.btn_find,
                       self.btn_preview, bar_separator, self.btn_settings):
            bottom_bar.append(widget)

        root.append(search_box)
        root.append(self.main_stack)
        root.append(bottom_bar)

        # The frame Lyra has: a flat header bar on the window's own ground, no
        # separator line under it — what Adw.ToolbarView gives by default.
        toolbar = Adw.ToolbarView(content=root)
        toolbar.add_top_bar(Adw.HeaderBar())
        self.set_content(toolbar)

    @staticmethod
    def _on_focus_leave(widget, handler):
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda _c: handler(widget))
        widget.add_controller(focus)

    def _apply_size(self):
        self.set_size_request(280, 200)
        w, h = geometry_mod.get_target_size()
        self.set_default_size(w, h)

    def _save_size(self):
        # Only the size: where the window was is the compositor's, and a
        # native Wayland client is never told.
        w, h = self.get_width(), self.get_height()
        if w > 1 and h > 1:
            settings_mod.save_size(w, h)

    def _reset_size(self):
        settings_mod.reset_geometry()
        self._apply_size()

    def _refresh_notes(self, query: str = ""):
        self._list_dirty = False
        # One read of the notes directory feeds all three of the dropdown, the
        # query and the rows: every note is parsed off disk here, and this runs
        # on every save, every search keystroke and every filter change.
        all_notes = notes_mod.list_notes()
        # Before the query runs: the dropdown may drop the tag being filtered
        # on (the last note carrying it just lost it), which resets the filter.
        self._sync_tag_filter(all_notes)

        # Both are emptied, only the visible one refilled: the hidden shape
        # holds no stale rows to flash on the next switch, and building the
        # widgets it isn't showing would be work for nothing.
        self._clear_note_containers()
        self._apply_notes_view()

        if query:
            self._notes = notes_mod.search_notes(query, self._tag_filter, all_notes)
        else:
            self._notes = notes_mod.filter_by_tag(all_notes, self._tag_filter)

        # `None` is the All filter — the only view where the rows carry more
        # than one tag between them, so the only one where the `tag :` prefix
        # on each row says anything the dropdown isn't already saying.
        show_tag = self._tag_filter is None
        if self._notes_view == "grid":
            self._grid_cards = [
                NoteCard(note, self._delete_note_by_path, self._load_note_in_editor, show_tag=show_tag)
                for note in self._notes
            ]
            self._layout_grid()
        else:
            for note in self._notes:
                self.list_box.append(NoteRow(note, self._delete_note_by_path, show_tag=show_tag))

        self._set_status_count(len(self._notes))

    def _clear_note_containers(self):
        self.list_box.remove_all()
        self._grid_cards = []
        for column in self._grid_columns:
            self.grid_box.remove(column)
        self._grid_columns = []

    def _layout_grid(self):
        """Deal the cards into columns, each going to the shortest one so far.

        Greedy shortest-column packing is what keeps the columns near enough
        the same length without giving any card a height of its own: each is
        measured at the width it will actually get (`measure` for that width,
        the same question GTK asks when allocating it), so a card is
        exactly as tall as its own title and preview and the one beside it is
        free to be a different height. Called only on a change of cards, the
        column count being fixed — a resize just makes the same columns wider.
        """
        width = self.grid_scroll.get_width()
        if width <= 1:
            # Before the first allocation — the panel may still be hidden.
            width = geometry_mod.get_target_size()[0]

        self._grid_columns = []
        for _ in range(_GRID_COLS):
            column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            column.set_valign(Gtk.Align.START)
            column.set_hexpand(True)
            self.grid_box.append(column)
            self._grid_columns.append(column)

        col_width = max(1, width // _GRID_COLS)
        heights = [0] * _GRID_COLS
        for card in self._grid_cards:
            shortest = heights.index(min(heights))
            self._grid_columns[shortest].append(card)
            heights[shortest] += card.measure(Gtk.Orientation.VERTICAL, col_width)[1]

    def _apply_notes_view(self):
        """Point the list stack at the shape the notes are set to be shown in.

        One setting for both lists: the trash is the notes list with different
        rows in it, and a trash that stayed a list while the notes were a grid
        would read as a different place rather than the same one.
        """
        self.list_stack.set_visible_child_name(
            "list" if self._notes_view == "list" else "grid")

    def _sync_view_toggle(self):
        """The button offers the shape the list is *not* in, so its icon is
        the other view rather than the current one."""
        grid = self._notes_view == "grid"
        self.btn_view_toggle.set_icon_name(
            "view-list-symbolic" if grid else "view-grid-symbolic")
        self.btn_view_toggle.set_tooltip_text("List view" if grid else "Grid view")

    def _on_toggle_notes_view(self, btn):
        self._notes_view = "grid" if self._notes_view == "list" else "list"
        settings_mod.save_notes_view(self._notes_view)
        self._sync_view_toggle()
        if self._trash_mode:
            self._refresh_trash()
        else:
            self._refresh_notes(self.search.get_text())

    def _sync_tag_filter(self, notes: list | None = None):
        """Rebuild the tag dropdown, but only when the tags in use changed.

        _refresh_notes() runs on every save, and rebuilding the model each
        time would close the popup mid-click and churn the selection. `notes`
        is the list it has already read, counted here instead of read again.
        """
        items = notes_mod.list_tags(notes)
        if items == self._tag_filter_items:
            return
        self._tag_filter_items = items

        self._suppress_tag_filter = True
        ids, labels = [_TAG_ALL], ["All"]
        for tag, count in items:
            if tag:
                ids.append(tag)
                labels.append(f"{tag} ({count})")
            else:
                ids.append(_TAG_NONE)
                labels.append(f"Untagged ({count})")
        self._tag_filter_ids = ids
        self.tag_filter.set_model(Gtk.StringList.new(labels))
        current = self._filter_id()
        if current not in ids:
            # The filtered tag is gone from every note — fall back to All.
            self._tag_filter = None
            current = _TAG_ALL
        self.tag_filter.set_selected(ids.index(current))
        self._suppress_tag_filter = False

    def _filter_id(self) -> str:
        if self._tag_filter is None:
            return _TAG_ALL
        return _TAG_NONE if self._tag_filter == "" else self._tag_filter

    def _on_tag_filter_changed(self, combo, _pspec):
        if self._suppress_tag_filter:
            return
        index = combo.get_selected()
        if index >= len(self._tag_filter_ids):
            return
        active_id = self._tag_filter_ids[index]
        if active_id == _TAG_ALL:
            self._tag_filter = None
        elif active_id == _TAG_NONE:
            self._tag_filter = ""
        else:
            self._tag_filter = active_id
        self._refresh_notes(self.search.get_text())

    def _sync_tag_choices(self):
        """Offer the tags already in use as options in the editor's combo."""
        tags = [tag for tag, _ in notes_mod.list_tags() if tag]
        if tags == self._tag_choices:
            return
        self._tag_choices = tags
        menu = Gio.Menu()
        for tag in [_UNTAGGED_TEXT, *tags]:
            item = Gio.MenuItem.new(tag, None)
            item.set_action_and_target_value("panel.pick-tag", GLib.Variant("s", tag))
            menu.append_item(item)
        self.tag_menu_button.set_menu_model(menu)

    def _restore_last_note(self):
        """Open the last note if it's still recent, otherwise show the list.

        The note only counts as "still open" for `remember_note_minutes` after
        the last interaction with it (0 disables the shortcut) — past that the
        panel opens on the list, as it does for a first-time show.
        """
        minutes = settings_mod.load_settings()["remember_note_minutes"]
        note = None
        if minutes:
            last_path = notes_mod.get_last_note_path(minutes * 60)
            if last_path:
                note = notes_mod.load_note(last_path)
        if note:
            self._load_note_in_editor(note)
        else:
            if self._preview_mode:
                self._on_toggle_preview(None)
            self._clear_editor()
            self._show_list_view()

    # --- view switching (list ⇄ editor) ---

    def _in_editor_view(self) -> bool:
        return self.main_stack.get_visible_child_name() == "editor"

    def _show_list_view(self):
        # Where the saves made in the editor land in the list: they only
        # marked it stale (see _do_save) rather than rebuilding it each time.
        if self._list_dirty and not self._trash_mode:
            self._refresh_notes(self.search.get_text())
        self.main_stack.set_visible_child_name("list")
        self.search_box.set_visible(True)
        self._update_bottom_bar()
        self.bottom_bar.set_visible(True)
        self.search.grab_focus()

    def _show_editor_view(self):
        self.main_stack.set_visible_child_name("editor")
        self.search_box.set_visible(False)
        # The preview renders the title as an H1 of its own, so the meta row
        # would only repeat it there.
        self.meta_row.set_visible(not self._preview_mode)
        self._update_bottom_bar()
        self.bottom_bar.set_visible(True)
        self.text_view.grab_focus()

    def _update_bottom_bar(self):
        """Fill the bottom bar with the current destination's controls.

        Settings and the separator to its left are deliberately absent here:
        they hold the far-right slot in every view.
        """
        editing = self._in_editor_view()
        list_mode = not editing and not self._trash_mode
        self.btn_back.set_visible(not list_mode)
        self.btn_new.set_visible(list_mode)
        self._bar_spacer.set_visible(not list_mode)
        self.btn_open_trash.set_visible(list_mode)
        self.btn_empty_trash.set_visible(self._trash_mode and not editing)
        for btn in (self.btn_copy, self.btn_select_all, self.btn_find, self.btn_preview):
            btn.set_visible(editing)

    def _on_back(self, btn):
        # One back button for every nested destination — the editor first (the
        # trash list is what's behind a trashed note), then the trash itself.
        if self._in_editor_view():
            self._on_editor_back()
        else:
            self._on_close_trash(btn)

    def _on_editor_back(self, *_args):
        if self._preview_mode:
            self._on_toggle_preview(None)
        self._flush_save()
        self._clear_editor()
        if self._trash_mode:
            self._refresh_trash()
        else:
            self._refresh_notes(self.search.get_text())
        self._show_list_view()

    def _refresh_trash(self):
        self._clear_note_containers()
        self._apply_notes_view()

        trash_notes = notes_mod.list_trash()
        if self._notes_view == "grid":
            self._grid_cards = [
                TrashCard(note, self._restore_note, self._delete_permanently,
                          self._load_note_in_editor)
                for note in trash_notes
            ]
            self._layout_grid()
        else:
            for note in trash_notes:
                self.list_box.append(TrashRow(note, self._restore_note, self._delete_permanently))

        self._set_status_count(len(trash_notes), prefix="Trash · ")

    def _set_status_count(self, count: int, prefix: str = ""):
        if count:
            self.status_label.set_text(f"{prefix}{count} note{'s' if count != 1 else ''}")
            self.status_label.set_visible(True)
        else:
            self.status_label.set_text("")
            self.status_label.set_visible(False)

    def _clear_editor(self):
        self._close_find_bar()
        # A pending save would otherwise fire against the emptied buffer and
        # write it back over the note (or create a blank one).
        self._cancel_pending_save()
        # Emptying the buffer isn't an edit to undo — and undoing across it
        # would put the closed note's body back under whatever opens next.
        self._set_body("")
        self._set_meta("", "")
        self._current_path = None
        self._default_title = None
        notes_mod.set_last_note_path(None)

    def _load_note_in_editor(self, note: dict):
        self._close_find_bar()
        self._current_path = note["path"]
        self._default_title = None
        if not self._trash_mode:
            notes_mod.set_last_note_path(self._current_path)
        # Only the body: the first line is the header, and it belongs to the
        # meta row above the buffer.
        self._set_body(note["body"])
        self._sync_tag_choices()
        self._set_meta(note["title"], note["tag"])
        if self._preview_mode:
            self._render_preview()
        self._show_editor_view()

    def _set_body(self, text: str):
        """Fill the buffer from code: not an edit (no autosave) and not
        something to undo — the history starts over with each note."""
        buf = self.text_view.get_buffer()
        buf.handler_block_by_func(self._on_content_changed)
        buf.begin_irreversible_action()
        buf.set_text(text)
        buf.end_irreversible_action()
        buf.handler_unblock_by_func(self._on_content_changed)

    def _set_meta(self, title: str, tag: str):
        """Fill the meta row without it reading as a user edit."""
        self._suppress_meta_save = True
        self.title_entry.set_text(title)
        self.tag_entry.set_text(tag or _UNTAGGED_TEXT)
        self._suppress_meta_save = False

    def _preview_source(self) -> str:
        """The note as standalone Markdown, title included.

        The buffer holds only the body now, so the H1 has to be put back or
        the rendered document would start mid-content.
        """
        buf = self.text_view.get_buffer()
        body = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        title = self.title_entry.get_text().strip()
        return f"# {title}\n\n{body}" if title else body

    def _schedule_save(self):
        self._cancel_pending_save()
        self._save_timeout = GLib.timeout_add(800, self._do_save)

    def _cancel_pending_save(self):
        if self._save_timeout is not None:
            GLib.source_remove(self._save_timeout)
            self._save_timeout = None

    def _flush_save(self):
        """Commit everything outstanding — before leaving the note behind.

        Not only the debounced body: the title and tag commit on focus-out,
        which never arrives when the note is left by Escape while one of them
        still holds the focus.
        """
        self._cancel_pending_save()
        if self._in_editor_view():
            self._do_save()

    def _do_save(self):
        self._save_timeout = None
        if self._trash_mode:
            return False
        buf = self.text_view.get_buffer()
        body = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
        title = self.title_entry.get_text().strip()
        tag = self.tag_entry.get_text()
        if notes_mod.normalize_tag(tag) == _UNTAGGED_TEXT:
            tag = ""
        if not title:
            # Don't let a note end up called "Untitled" when its body already
            # says what it is. Writing the derived title back into the entry
            # keeps the list and the meta row agreeing; typing over it stops
            # the derivation, since the entry is no longer empty.
            title = self._derive_title(body)
            if title:
                self._set_meta(title, tag)
        if not body.strip() and (not title or title == self._default_title):
            # Nothing but the default title — an abandoned "new note" still
            # leaves no file behind.
            return False
        self._default_title = None
        self._current_path = notes_mod.save_note(self._current_path, title, tag, body)
        notes_mod.set_last_note_path(self._current_path)
        # The list is behind the editor here, so rebuilding it now is work
        # nobody can see — and this runs on every autosave, i.e. per 800ms of
        # typing: re-reading every note off disk, rebuilding every row and, in
        # grid mode, dealing the whole masonry again. Mark it stale instead
        # and let the way back out rebuild it once.
        if self._in_editor_view():
            self._list_dirty = True
        else:
            self._refresh_notes(self.search.get_text())
        return False

    def _derive_title(self, body: str) -> str:
        for line in body.splitlines():
            line = line.strip().lstrip("#").strip()
            if line:
                return line[:60]
        return ""

    def _save_meta(self):
        """Commit the title/tag at a transition point — focus-out, Enter, or
        a pick from the dropdown.

        Deliberately not debounced like the body: the title drives the note's
        filename through save_note(), so saving mid-word would rename the file
        once per keystroke.
        """
        if self._suppress_meta_save or self._trash_mode:
            return
        self._cancel_pending_save()
        self._do_save()

    def _on_meta_focus_out(self, widget):
        # GTK keeps painting an entry's selection once it loses focus, so the
        # select-all a new note opens with would stay highlighted while the
        # caret is already down in the body. Collapse it to the caret.
        pos = widget.get_position()
        widget.select_region(pos, pos)
        self._save_meta()

    def _on_title_activate(self, entry):
        self._save_meta()
        self.text_view.grab_focus()

    def _on_tag_activate(self, entry):
        self._save_meta()
        self.text_view.grab_focus()

    def _on_tag_picked(self, _action, value):
        # A pick from the menu commits at once; typing in the entry waits for
        # focus-out/Enter.
        self.tag_entry.set_text(value.get_string())
        self._save_meta()

    def _on_open_settings(self, btn):
        dialog = SettingsDialog(self, self._apply_settings, self._reset_size)
        dialog.present()

    def _apply_settings(self, new_settings, changed_key=None):
        if changed_key in ("width_percent", "height_percent"):
            settings_mod.clear_remembered_geometry()
            self._apply_size()

    def _on_search(self, entry):
        if not self._trash_mode:
            self._refresh_notes(entry.get_text())

    def _on_row_activated(self, listbox, row):
        if hasattr(row, "note"):
            self._load_note_in_editor(row.note)

    def _on_new_note(self, btn):
        self._close_find_bar()
        self._cancel_pending_save()
        self._current_path = None
        notes_mod.set_last_note_path(None)
        self._set_body("")
        self._sync_tag_choices()
        # A note started while the list is filtered by a tag inherits it —
        # that filter is the category the user is currently working in.
        self._default_title = _default_note_title()
        self._set_meta(self._default_title, self._tag_filter or "")
        self._show_editor_view()
        self.title_entry.grab_focus()

    # --- trash ---

    def _on_open_trash(self, btn):
        if self._preview_mode:
            self._on_toggle_preview(None)
        self._trash_mode = True
        self.text_view.set_editable(False)
        self._clear_editor()
        self._set_meta_sensitive(False)
        self.search.set_sensitive(False)
        self.tag_filter.set_sensitive(False)
        self._refresh_trash()
        self._show_list_view()

    def _on_close_trash(self, btn):
        self._trash_mode = False
        self.text_view.set_editable(True)
        self._clear_editor()
        self._set_meta_sensitive(True)
        self.search.set_sensitive(True)
        self.tag_filter.set_sensitive(True)
        self._refresh_notes(self.search.get_text())
        self._show_list_view()

    def _set_meta_sensitive(self, sensitive: bool):
        """A trashed note opens read-only — that has to cover its header too,
        which lives outside the (already non-editable) text view."""
        self.title_entry.set_sensitive(sensitive)
        self.tag_combo.set_sensitive(sensitive)

    def _restore_note(self, path: Path):
        notes_mod.restore_note(path)
        if self._current_path == path:
            self._clear_editor()
        self._refresh_trash()

    def _delete_permanently(self, path: Path):
        if path.exists():
            path.unlink()
        if self._current_path == path:
            self._clear_editor()
        self._refresh_trash()

    def _on_empty_trash(self, btn):
        notes_mod.empty_trash()
        self._clear_editor()
        self._refresh_trash()

    # --- preview ---

    def _render_preview(self):
        """Show the current note rendered, creating the WebView if needed.

        Each view gets its own ephemeral NetworkSession, so that nothing of
        WebKit's is left running once the view is dropped.
        """
        if self.web_view is None:
            WebKit = _webkit()
            wk_settings = WebKit.Settings()
            wk_settings.set_enable_javascript(False)
            self.web_view = WebKit.WebView(
                network_session=WebKit.NetworkSession.new_ephemeral(), settings=wk_settings
            )
            self.web_view.set_vexpand(True)
            self.editor_stack.add_named(self.web_view, "preview")
        self.web_view.load_html(
            preview_mod.build_preview_html(self._preview_source(), self),
            "file:///",
        )
        self.editor_stack.set_visible_child_name("preview")

    def _drop_preview(self):
        """Drop the WebView, ending WebKit's helper processes with it."""
        if self.web_view is not None:
            self.web_view.terminate_web_process()
            self.editor_stack.remove(self.web_view)
            self.web_view = None

    def _on_toggle_preview(self, btn):
        self._preview_mode = not self._preview_mode
        self._close_find_bar()
        self.btn_find.set_sensitive(not self._preview_mode)
        self.meta_row.set_visible(not self._preview_mode)
        if self._preview_mode:
            self._render_preview()
            self.btn_preview.set_icon_name("document-edit-symbolic")
            self.btn_preview.set_tooltip_text("Edit")
        else:
            self.editor_stack.set_visible_child_name("editor")
            self._drop_preview()
            self.btn_preview.set_icon_name("view-reveal-symbolic")
            self.btn_preview.set_tooltip_text("Preview")

    # --- find in note ---

    def _sync_find_colors(self):
        # Only the background: the tokens are mostly the view's own ground, so
        # the theme's text colour stays readable on them in light and dark.
        context = self.text_view.get_style_context()
        for tag, name, fallback in (
            (self.find_tag, "ds_highlight_bg", "#ffe066"),
            (self.find_tag_current, "ds_highlight_strong_bg", "#ff9800"),
        ):
            found, rgba = context.lookup_color(name)
            if not found:
                rgba = Gdk.RGBA()
                rgba.parse(fallback)
            tag.set_property("background-rgba", rgba)

    def _on_toggle_find(self, btn):
        if self.find_revealer.get_reveal_child():
            self._close_find_bar()
        else:
            self.find_revealer.set_reveal_child(True)
            self.find_entry.grab_focus()

    def _close_find_bar(self):
        self.find_revealer.set_reveal_child(False)
        self._clear_find_highlights()
        self.find_entry.set_text("")
        self.find_count_label.set_text("")

    def _clear_find_highlights(self):
        buf = self.text_view.get_buffer()
        buf.remove_tag(self.find_tag, buf.get_start_iter(), buf.get_end_iter())
        buf.remove_tag(self.find_tag_current, buf.get_start_iter(), buf.get_end_iter())
        self._find_matches = []
        self._find_index = -1

    def _on_find_changed(self, entry):
        self._run_find(entry.get_text())

    def _run_find(self, query: str):
        buf = self.text_view.get_buffer()
        self._clear_find_highlights()
        self._sync_find_colors()
        if not query:
            self.find_count_label.set_text("")
            return
        start = buf.get_start_iter()
        while True:
            match = start.forward_search(query, Gtk.TextSearchFlags.CASE_INSENSITIVE, None)
            if not match:
                break
            match_start, match_end = match
            buf.apply_tag(self.find_tag, match_start, match_end)
            self._find_matches.append((match_start.get_offset(), match_end.get_offset()))
            start = match_end
        if self._find_matches:
            self._goto_find_match(0)
        else:
            self.find_count_label.set_text("0/0")

    def _goto_find_match(self, index: int):
        if not self._find_matches:
            return
        buf = self.text_view.get_buffer()
        if self._find_index != -1:
            s, e = self._find_matches[self._find_index]
            buf.remove_tag(self.find_tag_current, buf.get_iter_at_offset(s), buf.get_iter_at_offset(e))
        self._find_index = index % len(self._find_matches)
        s, e = self._find_matches[self._find_index]
        start_iter = buf.get_iter_at_offset(s)
        end_iter = buf.get_iter_at_offset(e)
        buf.apply_tag(self.find_tag_current, start_iter, end_iter)
        buf.place_cursor(start_iter)
        self.text_view.scroll_to_iter(start_iter, 0.1, False, 0, 0)
        self.find_count_label.set_text(f"{self._find_index + 1}/{len(self._find_matches)}")

    def _on_find_next(self, *_args):
        if self._find_matches:
            self._goto_find_match(self._find_index + 1)

    def _on_find_prev(self, *_args):
        if self._find_matches:
            self._goto_find_match(self._find_index - 1)

    def _on_find_key_press(self, _controller, keyval, _keycode, state):
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            mods = state & Gtk.accelerator_get_default_mod_mask()
            if mods == Gdk.ModifierType.SHIFT_MASK:
                self._on_find_prev()
                return True
        return False

    def _on_copy(self, btn):
        buf = self.text_view.get_buffer()
        clipboard = self.get_clipboard()
        if buf.get_has_selection():
            buf.copy_clipboard(clipboard)
        else:
            text = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)
            clipboard.set_content(Gdk.ContentProvider.new_for_value(
                GObject.Value(GObject.TYPE_STRING, text)))

    def _on_select_all(self, btn):
        buf = self.text_view.get_buffer()
        buf.select_range(buf.get_start_iter(), buf.get_end_iter())
        self.text_view.grab_focus()

    def _undo_target(self) -> bool:
        """Whether an undo shortcut belongs to the body right now: only while
        the text view itself has the focus and is editable — the title, tag
        and find entries have their own, and a preview or a trashed note has
        nothing to undo."""
        return self.text_view.has_focus() and self.text_view.get_editable()

    def _on_content_changed(self, buf):
        self._schedule_save()
        if self.find_revealer.get_reveal_child() and self.find_entry.get_text():
            self._run_find(self.find_entry.get_text())

    def _delete_note_by_path(self, path):
        notes_mod.delete_note(path)
        if self._current_path == path:
            self._clear_editor()
        self._refresh_notes(self.search.get_text())

    def _on_key_press(self, _controller, keyval, _keycode, state):
        if keyval == Gdk.KEY_Escape:
            if self.find_revealer.get_reveal_child():
                self._close_find_bar()
                return True
            # Escape is the back button: it unwinds one nested destination at
            # a time — find bar → note → trash → notes list — and only hides
            # the panel once there's nothing left to back out of.
            if self._in_editor_view() or self._trash_mode:
                self._on_back(None)
                return True
            self._hide()
            return True
        # Ctrl+Z and Ctrl+Shift+Z are the text view's own; Ctrl+Y, the other
        # habit for redo, is not, so it is added here for the body.
        mods = state & Gtk.accelerator_get_default_mod_mask()
        if (Gdk.keyval_to_lower(keyval) == Gdk.KEY_y
                and mods == Gdk.ModifierType.CONTROL_MASK and self._undo_target()):
            self.text_view.get_buffer().redo()
            self.text_view.scroll_mark_onscreen(self.text_view.get_buffer().get_insert())
            return True
        return False

    def _on_close_request(self, _window):
        self._hide()
        return True

    def _on_active_changed(self, _window, _pspec):
        if self.is_active():
            if self._hide_timeout:
                GLib.source_remove(self._hide_timeout)
                self._hide_timeout = None
            return
        self._focus_lost_at = time.monotonic()
        if not self.get_visible() or not settings_mod.load_settings()["hide_on_focus_out"]:
            return
        # A window of our own taking the focus (the settings dialog) is not
        # the user leaving the panel.
        if any(w.is_active() for w in Gtk.Window.list_toplevels() if w is not self):
            return
        if self._hide_timeout:
            GLib.source_remove(self._hide_timeout)
        self._hide_timeout = GLib.timeout_add(200, self._hide_after_focus_out)

    def _hide_after_focus_out(self):
        self._hide_timeout = None
        if not self.is_active():
            self._hide()
        return False

    def _hide(self):
        # Dismissing the panel is a transition point: commit the debounced save
        # now, or the next show would reload the note from a stale file.
        self._flush_save()
        self._save_size()
        self._hidden_at = time.monotonic()
        if self._trash_mode:
            self._on_close_trash(None)
        elif self._in_editor_view() and self._current_path:
            # Re-stamp the pointer: the note stays "current" for the configured
            # window counted from here — dismissing the panel is the last
            # interaction with it, not the last keystroke.
            notes_mod.set_last_note_path(self._current_path)
        # A hidden panel needs no renderer. _preview_mode stays as it was, so a
        # note reopened by _restore_last_note comes back rendered (and rebuilds
        # the view then).
        self._drop_preview()
        self.set_visible(False)

    def _request_focus(self):
        if self._in_editor_view():
            self.text_view.grab_focus()
        else:
            self.search.grab_focus()
        return False

    def _present(self, token: str | None):
        """Map the panel with the focus. A window that is already up can't
        take the focus back on Wayland without a token the compositor issued
        for a user action — but a window being mapped gets it, so raising one
        that is up but buried goes through an unmap first, which keeps
        everything in it."""
        if self.get_visible():
            self.set_visible(False)
        if token:
            self.set_startup_id(token)
        self.present()
        GLib.idle_add(self._request_focus)

    def toggle(self, token: str | None = None):
        if self.get_visible():
            # Without keep-above the panel stays visible but buried behind
            # whatever window took the focus, which reads as "hidden" — in that
            # case the toggle must raise it, not hide it. The focus-out caused
            # by the tray click itself lands a few ms before this call, so a
            # very recent focus loss still counts as "was on top".
            if not self.is_active() and time.monotonic() - self._focus_lost_at > 0.3:
                self._present(token)
                return
            self._hide()
        else:
            if time.monotonic() - self._hidden_at < 0.3:
                return
            self._apply_size()
            self._refresh_notes(self.search.get_text())
            self._restore_last_note()
            self._present(token)


def _webkit():
    """WebKitGTK 6, the GTK4 one — loaded on the first preview, so the panel
    itself starts (and runs) without it."""
    gi.require_version("WebKit", "6.0")
    from gi.repository import WebKit
    return WebKit

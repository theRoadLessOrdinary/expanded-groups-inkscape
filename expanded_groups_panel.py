"""
The actual Expanded Groups browse panel: a native-layers-style tree.
Launched detached by expanded_groups.py (not a child process Inkscape
waits on), so it can stay open indefinitely without blocking the main
Inkscape window.

Top-level rows are group names; expanding one reveals its member object
ids as child rows. Clicking a group row selects every member live on
canvas; clicking an object row selects just that one. Ctrl+click adds a
row to the selection or takes it out, Shift+click selects every row from
the last one clicked to this one, and the canvas selection becomes
everything in all the selected rows. Right-click and Delete act on all
the selected rows. Double-click (or
Rename, toolbar/context menu) renames a group inline. Delete removes a
group's membership from all its objects, or - on an object row - just
that one object's membership in its parent group. No nested groups
(groups are flat; only the object rows nest, for display).

Drag and drop: drag rows inside Stitch Order to change the sewing order;
drag a group up or down to change the order groups are listed in; drag an
object up or down inside its own group to change the order that group's
objects are listed in (list order only, the drawing does not change); drag an
object onto another group (or onto one of its objects) to move it there,
or hold Ctrl while dropping to add it to that group and keep it in its
own. Shift/Ctrl+click several rows of the same kind to drag them together.
The new stitch order goes through Stitch Order's hidden Reorder action and
group changes through this extension's hidden group_apply.py, both told
what to do through a small file (ORDER_PENDING_PATH, GROUP_APPLY_PENDING_PATH).
The group order is saved on the root <svg> as trlo:group_order, and each
group's object order as trlo:item_order (JSON {group name: [id, ...]}).

This never touches the SVG file. It loads its starting model from the
JSON snapshot expanded_groups.py wrote, and every mutation goes out live
through Inkscape's D-Bus Actions interface, which runs group_apply.py on
the open document (rename, delete, remove, move and the group order), so
edits land in Inkscape's own in-memory document
and stay correctly tracked by undo/unsaved-changes - this script never
writes to disk itself. Its own model is then updated optimistically to
match, since there's no D-Bus query to read live attribute values back.

Because of that, the list can fall behind the document, for example
when an object in a group is deleted on the canvas. It reads the document
again (EMBED_SNAPSHOT_PATH) whenever that file changes: group_apply.py
writes it after every group change, the Refresh button and choosing
Browse Groups again while the window is open write it too. Rows of
objects that are no longer in the document drop out then. Removing such a
row from Stitch Order reads the document first, since Stitch Order's own
Remove needs the object to exist.

Stitch Order can hold sections: named blocks of the stitch order, nested as
deep as wanted, for the user's own use (sewing ignores them). Each numbered
object keeps its section path (trlo:stitch_section); Stitch Order keeps every
section in one unbroken block. Sections are made from selected rows (New
Section), renamed inline, dissolved (Delete), and dragged like objects.

The first row, Stitch Order, is not a named group: it lists the objects
numbered by the Stitch Order extension (stitch-order/), in sewing order.
It selects, hides and locks like a group. Adding to it and removing from it
run the Stitch Order extension's own Add/Remove/Clear actions, which leave
a record (ORDER_RECORD_PATH) this panel polls to update the row. The toolbar's Assign
button runs the same Assign To Group extension as the menu item; that
extension leaves a small record this panel polls to update its list.
"""

import json
import os
import sys
import time
import warnings
warnings.filterwarnings('ignore')  # before the gi import in expanded_groups_dbus

os.environ.setdefault('NO_AT_BRIDGE', '1')  # see assign_group.py for why

import gi
gi.require_version('Gtk', '3.0')
from gi.repository import Gtk, Gdk, GLib

# Use Inkscape's window class so the taskbar groups this panel under the Inkscape icon
GLib.set_prgname('org.inkscape.Inkscape')
Gdk.set_program_class('Inkscape')

from expanded_groups_data import (LAST_ASSIGN_PATH, PENDING_TARGET_PATH, ORDER_RECORD_PATH,
                                   EMBED_SNAPSHOT_ACTION, EMBED_SNAPSHOT_PATH,
                                   ORDER_PENDING_PATH, GROUP_APPLY_PENDING_PATH, STYLES_RECORD_PATH,
                                   PANEL_PID_PATH, PANEL_FOCUS_REQUEST_PATH, merge_names, ordered_members,
                                   SELECTION_REPORT_PATH, SELECTION_REPORT_ACTION, ADD_SECTION_PENDING_PATH)
from expanded_groups_dbus import select_by_id_live, run_extension_live, set_hidden_live, set_locked_live, quiet_stderr

VERSION = "3.22.0"

# Pause between a live D-Bus select and the extension run that acts on it.
LIVE_ACTION_PAUSE = 0.05

# TreeStore columns: icon name, display text, kind ("group"/"object"), id
# (group name for a group row, object id for an object row)
# plus the eye/lock icon names shown at the right of each row
COL_ICON, COL_NAME, COL_KIND, COL_ID, COL_EYE, COL_LOCK = range(6)

# The Stitch Order row: kind "order", its object rows kind "order-object".
# Its id can't clash with a group name typed by the user.
ORDER_ROW_ID = "\x00stitch-order"
# A section row's id is its path as JSON, kind "section".
SECTION_ICON = "format-indent-more"
NEW_SECTION_NAME = "New Section"
# Lock icon colors: red when locked, green when unlocked. Dark enough to read
# on a light theme and bright enough to read on a dark one.
LOCK_COLORS = {"object-locked-symbolic": "#d32f2f", "object-unlocked-symbolic": "#2e7d32"}
# Empty space after the last column, so the overlay scrollbar never covers
# the eye and lock icons.
RIGHT_MARGIN_PX = 16
ORDER_ADD_ACTION = 'maps-edge.stitch-order-add.noprefs'
ORDER_REMOVE_ACTION = 'maps-edge.stitch-order-remove.noprefs'
ORDER_CLEAR_ACTION = 'maps-edge.stitch-order-clear.noprefs'
ORDER_REORDER_ACTION = 'maps-edge.stitch-order-reorder.noprefs'
# Group membership is written by an extension, not object-set-attribute:
# that action takes the attribute name literally, so "{namespace}group"
# was saved as a broken attribute, and a prefix like "trlo:group" only
# works when Inkscape knows that prefix for this document.
GROUP_APPLY_ACTION = 'trlo.group-apply.noprefs'

# Rows are only dragged inside this window.
DRAG_TARGETS = [Gtk.TargetEntry.new('expanded-groups-row', Gtk.TargetFlags.SAME_WIDGET, 0)]
# Scroll the list while a drag is this close to its top or bottom edge (px).
DRAG_SCROLL_EDGE = 24
DRAG_SCROLL_STEP = 12
BEFORE = Gtk.TreeViewDropPosition.BEFORE
AFTER = Gtk.TreeViewDropPosition.AFTER
INTO = Gtk.TreeViewDropPosition.INTO_OR_BEFORE


class ExpandedGroupsPanel:

    def __init__(self, by_name, by_id, states, stitch_order=(), inkscape_pid=None, group_order=(),
                 labels=None, host_window=None, status=None, snapshot_path=None, group_styles=None,
                 item_order=None, stitch_sections=None):
        # host_window set: the list is built into another window (the Map's
        # Edge Tool Panel's Groups tab) instead of a window of its own. The
        # host owns the window, its focus and closing; status (a function)
        # shows messages in the host's status bar, and the list reloads
        # whenever snapshot_path changes (Refresh writes a new one).
        self.host_window = host_window
        self.status_cb = status
        # Both kinds of window reload when the document's groups are read again.
        self.snapshot_path = snapshot_path or EMBED_SNAPSHOT_PATH
        self.snapshot_mtime = self._mtime(self.snapshot_path)
        self.labels = dict(labels or {})  # {id: Inkscape label}; rows show the label, else the id
        self.inkscape_pid = inkscape_pid  # the window closes when this process ends
        self.group_order = list(group_order)  # names in dragged order; others follow, sorted
        # {group name: [id, ...]}: each group's objects in dragged order;
        # members not in it follow in document order (see group_members)
        self.item_order = dict(item_order or {})
        self.by_name = by_name  # {group_name: [id, ...]}
        self.by_id = by_id      # {id: [name, ...]}
        self.states = states    # {id: {'hidden': bool, 'locked': bool}}
        self.stitch_order = list(stitch_order)  # [id, ...] in sewing order
        self.stitch_sections = dict(stitch_sections or {})  # {id: [section, ...]}
        self.group_styles = dict(group_styles or {})  # {group name: {property: value}}
        self.last_styles_mtime = self._mtime(STYLES_RECORD_PATH)
        self.last_assign_mtime = self._assign_mtime()
        self.last_order_mtime = self._mtime(ORDER_RECORD_PATH)
        self.last_focus_mtime = self._focus_mtime()
        self.drag_rows = []          # (kind, id, parent group) of the rows being dragged
        self.drag_y = None           # last drag height over the list, for scrolling
        self.hold_selection = False  # keep a multi-row selection while it may be dragged
        self.pending_click = None    # the click to finish on release if no drag starts
        self.anchor_path = None      # where a Shift+click range starts
        with quiet_stderr():
            if host_window is None:
                self.build_dialog()
            else:
                self.window = host_window
                self.widget = self.build_content()
                self.tree.connect("key-press-event", self.on_key_press)
                host_window.connect("focus-in-event", self.on_focus_in)
                GLib.timeout_add(500, self.poll_assign)

    def build_dialog(self):
        win = Gtk.Window(title=f"Expanded Groups v{VERSION}")
        win.set_default_size(360, 460)
        win.connect("destroy", self.on_destroy)
        win.connect("key-press-event", self.on_key_press)
        win.connect("focus-in-event", self.on_focus_in)
        self.window = win

        # Claims single-instance status for this launcher's "already open?"
        # check. Written after the window exists so a focus request arriving
        # right after this can find self.window ready.
        try:
            with open(PANEL_PID_PATH, 'w') as f:
                f.write(str(os.getpid()))
        except OSError:
            pass

        win.add(self.build_content())
        win.show_all()
        GLib.timeout_add(500, self.poll_assign)

    def build_content(self):
        """The toolbar and list (plus a status bar in a window of its own), as one box."""
        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)

        toolbar = Gtk.Toolbar()
        assign_btn = Gtk.ToolButton()
        self._set_toolbar_icon(assign_btn, "list-add-symbolic")
        assign_btn.set_label("Assign To Group...")
        assign_btn.set_is_important(True)
        assign_btn.set_tooltip_text("Assign the current canvas selection to a group (same as Extensions > Expanded Groups > Assign To Group)")
        assign_btn.connect("clicked", lambda b: self.assign_selection())
        toolbar.insert(assign_btn, -1)

        rename_btn = Gtk.ToolButton()
        self._set_toolbar_icon(rename_btn, "document-edit-symbolic")
        rename_btn.set_tooltip_text("Rename selected group")
        rename_btn.connect("clicked", lambda b: self.start_rename_selected())
        toolbar.insert(rename_btn, -1)

        delete_btn = Gtk.ToolButton()
        self._set_toolbar_icon(delete_btn, "edit-delete-symbolic")
        delete_btn.set_tooltip_text("Delete selected group, or remove selected object from its group")
        delete_btn.connect("clicked", lambda b: self.delete_selected())
        toolbar.insert(delete_btn, -1)

        highlight_btn = Gtk.ToolButton()
        self._set_toolbar_icon(highlight_btn, "edit-find-symbolic")
        highlight_btn.set_tooltip_text("Highlight Selected: select the rows of the objects selected on the canvas")
        highlight_btn.connect("clicked", lambda b: self.highlight_canvas_selection())
        toolbar.insert(highlight_btn, -1)

        refresh_btn = Gtk.ToolButton()
        self._set_toolbar_icon(refresh_btn, "view-refresh-symbolic")
        refresh_btn.set_tooltip_text("Read the groups from the document again")
        refresh_btn.connect("clicked", lambda b: self.request_snapshot())
        toolbar.insert(refresh_btn, -1)
        vbox.pack_start(toolbar, False, False, 0)

        self.store = Gtk.TreeStore(str, str, str, str, str, str)
        self.tree = Gtk.TreeView(model=self.store)
        self.tree.set_headers_visible(False)

        col = Gtk.TreeViewColumn("Name")
        icon_renderer = Gtk.CellRendererPixbuf()
        col.pack_start(icon_renderer, False)
        # The model keeps the icon name; the cell draws that icon as a
        # symbolic icon in the list's text color (selected text color on a
        # selected row), so it stays readable whatever the icon theme draws.
        col.set_cell_data_func(icon_renderer, self._name_icon_cell_data)
        self.text_renderer = Gtk.CellRendererText()
        self.text_renderer.connect("edited", self.on_name_edited)
        col.pack_start(self.text_renderer, True)
        col.add_attribute(self.text_renderer, "text", COL_NAME)
        col.set_expand(True)
        self.tree.append_column(col)

        # Eye and lock toggles, one icon column each (like Inkscape's own
        # Layers panel). Clicks are handled in on_button_press.
        self.eye_col = self._icon_column(COL_EYE)
        self.lock_col = self._icon_column(COL_LOCK)
        spacer = Gtk.TreeViewColumn("")
        spacer.set_sizing(Gtk.TreeViewColumnSizing.FIXED)
        spacer.set_fixed_width(RIGHT_MARGIN_PX)
        self.tree.append_column(spacer)

        self.tree.get_selection().set_mode(Gtk.SelectionMode.MULTIPLE)
        self.tree.get_selection().set_select_function(lambda *args: not self.hold_selection)
        self.tree.connect("button-press-event", self.on_button_press)
        self.tree.connect("button-release-event", self.on_button_release)

        actions = Gdk.DragAction.MOVE | Gdk.DragAction.COPY
        self.tree.enable_model_drag_source(Gdk.ModifierType.BUTTON1_MASK, DRAG_TARGETS, actions)
        self.tree.enable_model_drag_dest(DRAG_TARGETS, actions)
        self.tree.connect("drag-begin", self.on_drag_begin)
        self.tree.connect("drag-end", self.on_drag_end)
        self.tree.connect("drag-motion", self.on_drag_motion)
        self.tree.connect("drag-drop", self.on_drag_drop)

        scroll = Gtk.ScrolledWindow()
        scroll.add(self.tree)
        vbox.pack_start(scroll, True, True, 0)

        if self.status_cb is None:
            self.statusbar = Gtk.Statusbar()
            self.status_ctx = self.statusbar.get_context_id("main")
            vbox.pack_start(self.statusbar, False, False, 0)

        self.refresh_tree()
        return vbox

    def request_snapshot(self):
        """Ask Inkscape to write the document's groups again; poll_assign loads them."""
        if run_extension_live(EMBED_SNAPSHOT_ACTION):
            self.show_status("Reading groups from the document...")
        else:
            self.show_status("Could not reach Inkscape to read the groups")

    def read_snapshot(self, since=None):
        """The document's groups from EMBED_SNAPSHOT_PATH, or None when the
        file is missing, unreadable, or (with since) not newer than since."""
        mtime = self._mtime(self.snapshot_path)
        if since is not None and mtime == since:
            return None
        try:
            with open(self.snapshot_path) as f:
                snap = json.load(f)
        except (OSError, ValueError):
            return None
        self.snapshot_mtime = mtime
        return snap if isinstance(snap, dict) else None

    def sync_from_document(self):
        """Ask Inkscape for the document's groups and load them now. True
        when a fresh read arrived."""
        before = self._mtime(self.snapshot_path)
        if not run_extension_live(EMBED_SNAPSHOT_ACTION):
            return False
        snap = self.read_snapshot(since=before)
        if snap is None:
            return False
        self.load_snapshot(snap)
        return True

    def load_snapshot(self, snap):
        """Replace the whole model with a fresh read of the document."""
        expanded = self._expanded_groups()
        self.take_snapshot(snap)
        self.refresh_tree()
        self._restore_expanded(expanded)

    def take_snapshot(self, snap):
        """Replace the model (not the rows on screen) with a read of the document."""
        self.by_name = snap.get('by_name', {})
        self.by_id = snap.get('by_id', {})
        self.states = snap.get('states', {})
        self.stitch_order = list(snap.get('stitch_order', []))
        self.stitch_sections = dict(snap.get('stitch_sections', {}))
        self.group_order = list(snap.get('group_order', []))
        self.item_order = dict(snap.get('item_order', {}))
        self.group_styles = dict(snap.get('group_styles', {}))
        self.labels = dict(snap.get('labels', {}))

    def on_destroy(self, *args):
        try:
            os.remove(PANEL_PID_PATH)
        except OSError:
            pass
        Gtk.main_quit()

    def _icon_column(self, model_col):
        renderer = Gtk.CellRendererPixbuf()
        column = Gtk.TreeViewColumn("", renderer)
        if model_col == COL_LOCK:
            # Colored lock: the model keeps the icon name, the cell draws a
            # tinted copy of that icon.
            column.set_cell_data_func(renderer, self._lock_cell_data)
        else:
            column.add_attribute(renderer, "icon-name", model_col)
        self.tree.append_column(column)
        return column

    def _set_toolbar_icon(self, button, name):
        """Give a toolbar button the named symbolic icon, drawn in the same
        color as the toolbar's text so it has the text's contrast on a light
        or a dark theme (some icon themes draw these dim, faint or red).
        Redrawn whenever the theme's colors change."""
        self._tint_toolbar_icon(button, name)
        button.connect("style-updated", lambda b: self._tint_toolbar_icon(b, name))

    def _tint_toolbar_icon(self, button, name):
        size = Gtk.icon_size_lookup(Gtk.IconSize.LARGE_TOOLBAR)[1]
        scale = button.get_scale_factor()
        color = button.get_style_context().get_color(button.get_state_flags())
        key = (color.to_string(), scale)
        if getattr(button, "_icon_key", None) == key:
            return
        theme = Gtk.IconTheme.get_for_screen(button.get_screen())
        info = theme.lookup_icon_for_scale(name, size, scale, Gtk.IconLookupFlags.FORCE_SIZE)
        if info is not None:
            try:
                pixbuf, _ = info.load_symbolic(color, None, None, None)
                surface = Gdk.cairo_surface_create_from_pixbuf(pixbuf, scale, None)
                image = Gtk.Image.new_from_surface(surface)
                image.show()
                button.set_icon_widget(image)
                button._icon_key = key
                return
            except GLib.Error:
                pass
        button.set_icon_name(name)

    def _name_icon_cell_data(self, column, renderer, model, it, data=None):
        selected = self.tree.get_selection().iter_is_selected(it)
        renderer.set_property("surface", self._name_icon_surface(model[it][COL_ICON], selected))

    def _name_icon_surface(self, name, selected):
        """The row's icon as a symbolic icon in the list's text color (or the
        selected text color), cached per icon, color and screen scale.
        Falls back to the theme's plain icon when it has no symbolic one.
        The cache empties when the theme or its colors change."""
        if not name:
            return None
        cache = getattr(self, "_name_icon_cache", None)
        if cache is None:
            cache = self._name_icon_cache = {}
            theme = Gtk.IconTheme.get_for_screen(self.tree.get_screen())
            theme.connect("changed", lambda t: cache.clear())
            self.tree.connect("style-updated", lambda w: cache.clear())
        ctx = self.tree.get_style_context()
        ctx.save()
        ctx.add_class("cell")
        state = Gtk.StateFlags.SELECTED if selected else Gtk.StateFlags.NORMAL
        if selected and self.tree.has_focus():
            state |= Gtk.StateFlags.FOCUSED
        color = ctx.get_color(state)
        ctx.restore()
        scale = self.tree.get_scale_factor()
        key = (name, color.to_string(), scale)
        if key not in cache:
            surface = None
            theme = Gtk.IconTheme.get_for_screen(self.tree.get_screen())
            size = Gtk.icon_size_lookup(Gtk.IconSize.MENU)[1]
            symbolic = name if name.endswith("-symbolic") else name + "-symbolic"
            info = theme.choose_icon_for_scale([symbolic, name], size, scale,
                                               Gtk.IconLookupFlags.FORCE_SIZE)
            if info is not None:
                try:
                    pixbuf, _ = info.load_symbolic(color, None, None, None)
                    surface = Gdk.cairo_surface_create_from_pixbuf(pixbuf, scale, None)
                except GLib.Error:
                    surface = None
            cache[key] = surface
        return cache[key]

    def _lock_cell_data(self, column, renderer, model, it, data=None):
        renderer.set_property("surface", self._lock_surface(model[it][COL_LOCK]))

    def _lock_surface(self, name):
        """The lock icon tinted with its LOCK_COLORS color, cached per icon
        name and screen scale. None (an empty cell) if the theme lacks it."""
        scale = self.tree.get_scale_factor()
        cache = getattr(self, "_lock_cache", None)
        if cache is None:
            cache = self._lock_cache = {}
            theme = Gtk.IconTheme.get_for_screen(self.tree.get_screen())
            theme.connect("changed", lambda t: cache.clear())
        key = (name, scale)
        if key not in cache:
            surface = None
            theme = Gtk.IconTheme.get_for_screen(self.tree.get_screen())
            size = Gtk.icon_size_lookup(Gtk.IconSize.MENU)[1]
            info = theme.lookup_icon_for_scale(name, size, scale, Gtk.IconLookupFlags.FORCE_SIZE)
            if info is not None:
                color = Gdk.RGBA()
                color.parse(LOCK_COLORS.get(name, "#808080"))
                try:
                    pixbuf, _ = info.load_symbolic(color, None, None, None)
                    surface = Gdk.cairo_surface_create_from_pixbuf(pixbuf, scale, None)
                except GLib.Error:
                    surface = None
            cache[key] = surface
        return cache[key]

    def show_status(self, msg):
        if self.status_cb is not None:
            self.status_cb(msg)
            return
        self.statusbar.pop(self.status_ctx)
        self.statusbar.push(self.status_ctx, msg)

    # -- assign (runs the Assign To Group extension) -------------------------

    @staticmethod
    def _assign_mtime():
        try:
            return os.stat(LAST_ASSIGN_PATH).st_mtime_ns
        except OSError:
            return 0

    @staticmethod
    def _mtime(path):
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return 0

    @staticmethod
    def _focus_mtime():
        try:
            return os.stat(PANEL_FOCUS_REQUEST_PATH).st_mtime_ns
        except OSError:
            return 0

    def assign_selection(self):
        if run_extension_live('trlo.assign-group.noprefs'):
            self.show_status("Assign To Group opened in Inkscape...")

    def assign_selection_to(self, group_name):
        """Add the current canvas selection to an existing group: same
        extension as the menu item, but told which group so it doesn't ask."""
        with open(PENDING_TARGET_PATH, 'w') as f:
            json.dump({'name': group_name, 'time': time.time()}, f)
        if run_extension_live('trlo.assign-group.noprefs'):
            self.show_status(f"Adding selection to “{group_name}”...")
        else:
            try:
                os.remove(PENDING_TARGET_PATH)
            except OSError:
                pass

    def inkscape_gone(self):
        if self.inkscape_pid is None:
            return False
        try:
            os.kill(self.inkscape_pid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            return False
        return False

    def poll_assign(self):
        # Reload when the document's groups have been read again.
        snap = self.read_snapshot(since=self.snapshot_mtime)
        if snap is not None:
            self.load_snapshot(snap)
            self.show_status(f"Groups: {len(self.by_name)}")
        # Built into another window: that window handles Inkscape closing
        # and focus requests.
        if self.host_window is None and self.inkscape_gone():
            self.window.destroy()
            return False
        # Also checked here (same 500ms tick) rather than a separate timer:
        # the launcher touches PANEL_FOCUS_REQUEST_PATH instead of spawning
        # a second panel when one is already open, and this is how that
        # request reaches the existing window.
        focus_mtime = self._focus_mtime()
        if self.host_window is None and focus_mtime != self.last_focus_mtime:
            self.last_focus_mtime = focus_mtime
            self.window.present()

        # stitch_order.py leaves the whole order after each change.
        order_mtime = self._mtime(ORDER_RECORD_PATH)
        if order_mtime != self.last_order_mtime:
            self.last_order_mtime = order_mtime
            try:
                with open(ORDER_RECORD_PATH) as f:
                    rec = json.load(f)
                self.stitch_order = list(rec['ids'])
                self.stitch_sections = dict(rec.get('sections', {}))
                self.labels.update(rec.get('labels', {}))
                expanded = self._expanded_groups()
                self.refresh_tree()
                self._restore_expanded(expanded)
                self.show_status(f"Stitch order: {len(self.stitch_order)} object(s)")
            except (OSError, ValueError, KeyError):
                pass

        # group_apply.py leaves the group styles after it changes one.
        styles_mtime = self._mtime(STYLES_RECORD_PATH)
        if styles_mtime != self.last_styles_mtime:
            self.last_styles_mtime = styles_mtime
            try:
                with open(STYLES_RECORD_PATH) as f:
                    self.group_styles = dict(json.load(f)['styles'])
            except (OSError, ValueError, KeyError, TypeError):
                pass

        # assign_group.py leaves a record of each run; fold it into this
        # panel's model (there's no way to query Inkscape for it).
        mtime = self._assign_mtime()
        if mtime != self.last_assign_mtime:
            self.last_assign_mtime = mtime
            try:
                with open(LAST_ASSIGN_PATH) as f:
                    rec = json.load(f)
                name = rec['name']
                self.labels.update(rec.get('labels', {}))
                # Hidden/locked state of the added objects after the run
                # (they may have taken on the group's state).
                for node_id, st in (rec.get('states') or {}).items():
                    if isinstance(st, dict):
                        self.states[node_id] = {'hidden': bool(st.get('hidden')),
                                                'locked': bool(st.get('locked'))}
                for node_id in rec['ids']:
                    names = self.by_id.setdefault(node_id, [])
                    if name not in names:
                        names.append(name)
                self.rebuild_by_name()
                self.refresh_tree()
                self.show_status(f"Assigned {len(rec['ids'])} object(s) to “{name}”")
            except (OSError, ValueError, KeyError):
                pass
        return True

    # -- tree building ---------------------------------------------------

    def refresh_tree(self, renamed=None):
        """Rebuild the list from the model, keeping which rows are selected
        and expanded. renamed=(old, new) carries a renamed group's rows over."""
        selected = self.selected_rows() if len(self.store) else []
        scroll = self.tree.get_vadjustment().get_value()
        cursor = self._row_key(self.tree.get_cursor()[0])
        expanded = self._expanded_groups()
        if renamed:
            old, new = renamed
            selected = [(k, new if (k == "group" and i == old) else i, new if p == old else p)
                        for k, i, p in selected]
            expanded = {new if n == old else n for n in expanded}
        self.anchor_path = None
        self.store.clear()
        order = self.stitch_order
        oit = self.store.append(None, ["format-list-ordered", "Stitch Order", "order", ORDER_ROW_ID,
                                       self._eye_icon(self.group_hidden(order)),
                                       self._lock_icon(self.group_locked(order))])
        open_sections = []  # [(path, iter)] from the outermost down
        for n, node_id in enumerate(order, start=1):
            path = self.section_path(node_id)
            while open_sections and path[:len(open_sections[-1][0])] != open_sections[-1][0]:
                open_sections.pop()
            for depth in range(len(open_sections), len(path)):
                sub = path[:depth + 1]
                ids = self.section_members(sub)
                parent = open_sections[-1][1] if open_sections else oit
                sit = self.store.append(parent, [SECTION_ICON, sub[-1], "section", json.dumps(sub),
                                                 self._eye_icon(self.group_hidden(ids)),
                                                 self._lock_icon(self.group_locked(ids))])
                open_sections.append((sub, sit))
            self.store.append(open_sections[-1][1] if open_sections else oit,
                              ["text-x-generic", f"{n}. {self.name_of(node_id)}", "order-object", node_id,
                               self._eye_icon(self.state_of(node_id)['hidden']),
                               self._lock_icon(self.state_of(node_id)['locked'])])
        for name in self.ordered_group_names():
            members = self.group_members(name)
            git = self.store.append(None, ["folder", name, "group", name,
                                           self._eye_icon(self.group_hidden(members)),
                                           self._lock_icon(self.group_locked(members))])
            for node_id in members:
                self.store.append(git, ["text-x-generic", self.name_of(node_id), "object", node_id,
                                        self._eye_icon(self.state_of(node_id)['hidden']),
                                        self._lock_icon(self.state_of(node_id)['locked'])])
        self._restore_expanded(expanded)
        if renamed and cursor:
            kind, cid, parent = cursor
            cursor = (kind, new if (kind == "group" and cid == old) else cid,
                      new if parent == old else parent)
        path = self._find_row(cursor)
        if path is not None:
            self.tree.set_cursor(path, None, False)  # keeps keyboard focus on the same row
        self.tree.get_selection().unselect_all()
        self.reselect(selected)
        # put the list back where it was once GTK has laid out the new rows
        GLib.idle_add(lambda: self.tree.get_vadjustment().set_value(scroll) and False)

    def _row_key(self, path):
        """(kind, id, parent id) of the row at path, or None."""
        if path is None:
            return None
        it = self.store.get_iter(path)
        parent = self.store.iter_parent(it)
        row = self.store[it]
        return (row[COL_KIND], row[COL_ID], self.store[parent][COL_ID] if parent else None)

    def _find_row(self, key):
        """Path of the row matching a _row_key, or None."""
        if key is None:
            return None
        found = []

        def visit(model, path, it):
            if self._row_key(path) == key:
                found.append(path.copy())
                return True
            return False
        self.store.foreach(visit)
        return found[0] if found else None

    def name_of(self, node_id):
        """What a row shows for an object: its label, or its id if it has none."""
        return self.labels.get(node_id) or node_id

    def ordered_group_names(self):
        """Groups in the order they were dragged into, then the rest sorted."""
        names = [n for n in dict.fromkeys(self.group_order) if n in self.by_name]
        return names + sorted(n for n in self.by_name if n not in names)

    def group_members(self, name):
        """A group's object ids in the order the list shows them: the
        dragged order first, then the rest in document order."""
        return ordered_members(self.by_name.get(name, []), self.item_order.get(name))

    # -- eye / lock state ---------------------------------------------------

    def members(self, kind, item_id):
        """The object ids a row stands for."""
        if kind == "group":
            return self.group_members(item_id)
        if kind == "section":
            return self.section_members(json.loads(item_id))
        if kind == "order":
            return list(self.stitch_order)
        return [item_id]

    def state_of(self, node_id):
        return self.states.setdefault(node_id, {'hidden': False, 'locked': False})

    def group_hidden(self, ids):
        return bool(ids) and all(self.state_of(i)['hidden'] for i in ids)

    def group_locked(self, ids):
        return bool(ids) and all(self.state_of(i)['locked'] for i in ids)

    @staticmethod
    def _eye_icon(hidden):
        return "view-conceal-symbolic" if hidden else "view-reveal-symbolic"

    @staticmethod
    def _lock_icon(locked):
        return "object-locked-symbolic" if locked else "object-unlocked-symbolic"

    def toggle_state(self, kind, item_id, which, rows=None):
        """which is 'hidden' or 'locked'. The clicked row decides: a group row
        sets every member to the opposite of the group's current combined
        state (all on -> all off, otherwise all on); an object row flips that
        object. With rows (the selected rows, when the clicked one is among
        them), every object in all of them gets that same new state."""
        clicked = self.members(kind, item_id)
        if not clicked:
            return
        turn_on = not all(self.state_of(i)[which] for i in clicked)
        ids = list(dict.fromkeys(i for k, r, _ in (rows or [(kind, item_id, None)])
                                 for i in self.members(k, r)))
        self.select_live(ids)
        if which == 'hidden':
            ok = set_hidden_live(turn_on)
        else:
            ok = set_locked_live(turn_on)
        if not ok:
            return
        for i in ids:
            self.state_of(i)[which] = turn_on
        expanded = self._expanded_groups()
        self.refresh_tree()
        self._restore_expanded(expanded)
        word = {'hidden': ('Hid', 'Showed'), 'locked': ('Locked', 'Unlocked')}[which][0 if turn_on else 1]
        self.show_status(f"{word} {len(ids)} object(s)")

    def isolate_state(self, rows, which, this_value, other_value):
        """Set the objects in these rows to this_value and every other known
        object to other_value, for which='hidden' or 'locked'. Used by the
        "all but this" context menu items."""
        this_ids = set()
        for kind, item_id, _ in rows:
            this_ids.update(self.members(kind, item_id))
        other_ids = (set(self.by_id.keys()) | set(self.stitch_order)) - this_ids
        setter = set_hidden_live if which == 'hidden' else set_locked_live

        if this_ids:
            select_by_id_live(list(this_ids))
            setter(this_value)
            for i in this_ids:
                self.state_of(i)[which] = this_value
        if other_ids:
            select_by_id_live(list(other_ids))
            setter(other_value)
            for i in other_ids:
                self.state_of(i)[which] = other_value

        expanded = self._expanded_groups()
        self.refresh_tree()
        self._restore_expanded(expanded)
        verb = {'hidden': 'Hid', 'locked': 'Locked'}[which] if other_value else \
               {'hidden': 'Showed', 'locked': 'Unlocked'}[which]
        self.show_status(f"{verb} {len(other_ids)} object(s) other than {self.rows_label(rows)}")

    def _expanded_groups(self):
        """Ids of the expanded rows, at any depth."""
        names = set()

        def walk(it):
            while it is not None:
                if self.tree.row_expanded(self.store.get_path(it)):
                    names.add(self.store[it][COL_ID])
                    walk(self.store.iter_children(it))
                it = self.store.iter_next(it)
        walk(self.store.get_iter_first())
        return names

    def _restore_expanded(self, names):
        def walk(it):
            while it is not None:
                if self.store[it][COL_ID] in names:
                    self.tree.expand_row(self.store.get_path(it), False)
                    walk(self.store.iter_children(it))
                it = self.store.iter_next(it)
        walk(self.store.get_iter_first())

    def rebuild_by_name(self):
        by_name = {}
        for node_id, names in self.by_id.items():
            for name in names:
                by_name.setdefault(name, []).append(node_id)
        self.by_name = by_name

    def error(self, message):
        with quiet_stderr():
            dialog = Gtk.MessageDialog(
                transient_for=self.window, modal=True,
                message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.OK,
                text=message,
            )
            dialog.run()
            dialog.destroy()

    def confirm(self, text, secondary):
        with quiet_stderr():
            dialog = Gtk.MessageDialog(
                transient_for=self.window, modal=True,
                message_type=Gtk.MessageType.QUESTION, buttons=Gtk.ButtonsType.YES_NO,
                text=text,
            )
            dialog.format_secondary_text(secondary)
            response = dialog.run()
            dialog.destroy()
        return response == Gtk.ResponseType.YES

    def selected_rows(self):
        """(kind, id, parent group or None) for each selected row."""
        model, paths = self.tree.get_selection().get_selected_rows()
        rows = []
        for path in paths:
            it = model.get_iter(path)
            parent = model.iter_parent(it)
            rows.append((model[it][COL_KIND], model[it][COL_ID],
                         model[parent][COL_ID] if parent is not None else None))
        return rows

    def reselect(self, rows):
        """Select these (kind, id, parent) rows again after a refresh. An
        object that moved to another group is selected where it is now."""
        wanted = set(rows)
        selection = self.tree.get_selection()
        found, moved = set(), {}

        def walk(it, parent):
            while it is not None:
                row = self.store[it]
                key = (row[COL_KIND], row[COL_ID], parent)
                if key in wanted:
                    selection.select_iter(it)
                    found.add(key)
                else:
                    moved.setdefault(key[:2], []).append(it)
                walk(self.store.iter_children(it), row[COL_ID])
                it = self.store.iter_next(it)
        walk(self.store.get_iter_first(), None)
        for key in wanted - found:
            for it in moved.get(key[:2], []):
                selection.select_iter(it)

    def rows_label(self, rows):
        if len(rows) == 1:
            kind, item_id, _ = rows[0]
            if kind == "order":
                return "“Stitch Order”"
            if kind == "section":
                return f"“{json.loads(item_id)[-1]}”"
            return f"“{item_id if kind == 'group' else self.name_of(item_id)}”"
        return f"the {len(rows)} selected rows"

    def _selected_iter(self):
        """The first selected row (rename and delete act on one row)."""
        model, paths = self.tree.get_selection().get_selected_rows()
        return model.get_iter(paths[0]) if paths else None

    def select_rows_on_canvas(self):
        """Select, on the canvas, everything in all the selected rows."""
        model, paths = self.tree.get_selection().get_selected_rows()
        ids, seen = [], set()
        for path in paths:
            row = model[path]
            for node_id in self.members(row[COL_KIND], row[COL_ID]):
                if node_id not in seen:
                    seen.add(node_id)
                    ids.append(node_id)
        self.select_live(ids)
        self.show_status(f"Selected {len(ids)} object(s) in {len(paths)} row(s)")

    def select_live(self, ids):
        self.sent_ids = set(ids)
        return select_by_id_live(ids)

    def on_focus_in(self, *args):
        # Inkscape sends no selection-changed signal, so ask when the user comes back to this panel.
        if self.tree.get_mapped():
            GLib.idle_add(self.highlight_canvas_selection, True)
        return False

    def highlight_canvas_selection(self, auto=False):
        """Select the rows of the objects selected on the canvas (Inkscape
        can't tell this window when its selection changes, so it is asked)."""
        try:
            os.remove(SELECTION_REPORT_PATH)
        except OSError:
            pass
        if not run_extension_live(SELECTION_REPORT_ACTION):
            if not auto:
                self.show_status("Could not reach Inkscape to read its selection")
            return
        try:
            with open(SELECTION_REPORT_PATH) as f:
                report = json.load(f)
            wanted = set(report.get('ids', []))
        except (OSError, ValueError):
            if not auto:
                self.show_status("Could not read Inkscape's selection")
            return
        # Automatic runs leave the rows alone when the canvas holds what this panel selected.
        if auto and (not wanted or set(report.get('selected', [])) == getattr(self, 'sent_ids', None)):
            return
        if not wanted:
            self.show_status("Nothing is selected on the canvas")
            return
        selection = self.tree.get_selection()
        selection.unselect_all()
        self.anchor_path = None
        found, first = set(), None

        def walk(it):
            nonlocal first
            while it is not None:
                row = self.store[it]
                if row[COL_KIND] in ("object", "order-object") and row[COL_ID] in wanted:
                    path = self.store.get_path(it)
                    self.tree.expand_to_path(path)
                    selection.select_iter(it)
                    found.add(row[COL_ID])
                    if first is None:
                        first = path
                walk(self.store.iter_children(it))
                it = self.store.iter_next(it)
        walk(self.store.get_iter_first())
        if first is None:
            self.show_status("None of the selected objects is in a group or the Stitch Order")
            return
        self.tree.scroll_to_cell(first, None, True, 0.3, 0)
        self.show_status(f"Highlighted {len(found)} selected object(s)")

    # -- click to select / double-click to rename -------------------------

    def on_button_press(self, widget, event):
        if event.button == 3:
            self.show_context_menu(event)
            return True  # otherwise the tree would select only this row
        if event.button != 1:
            return False

        path_info = self.tree.get_path_at_pos(int(event.x), int(event.y))
        if path_info is None:
            return False
        path = path_info[0]
        it = self.store.get_iter(path)
        kind = self.store[it][COL_KIND]
        item_id = self.store[it][COL_ID]

        if path_info[1] in (self.eye_col, self.lock_col):
            which = 'hidden' if path_info[1] is self.eye_col else 'locked'
            if event.type == Gdk.EventType.BUTTON_PRESS:
                # On one of several selected rows it acts on all of them.
                selection = self.tree.get_selection()
                rows = None
                if selection.path_is_selected(path) and selection.count_selected_rows() > 1:
                    rows = self.selected_rows()
                self.toggle_state(kind, item_id, which, rows)
            return True

        if event.type == Gdk.EventType._2BUTTON_PRESS and kind in ("group", "section"):
            GLib.idle_add(self.start_rename, path)
            return False

        # Shift+click selects every row from the last one clicked to this one
        # (Ctrl+Shift adds them to the selection). Ctrl+click adds the row to
        # the selection, or takes it out again.
        shift = event.state & Gdk.ModifierType.SHIFT_MASK
        ctrl = event.state & Gdk.ModifierType.CONTROL_MASK
        selection = self.tree.get_selection()
        if shift and self.anchor_path is not None:
            if not ctrl:
                selection.unselect_all()
            selection.select_range(self.anchor_path, path)
            self.select_rows_on_canvas()
            return True
        if shift or ctrl:
            if selection.path_is_selected(path):
                selection.unselect_path(path)
            else:
                selection.select_path(path)
            self.anchor_path = path.copy()
            self.select_rows_on_canvas()
            return True

        # A plain press on one of several selected rows may start dragging
        # them all, so the selection waits until the button comes up.
        selection = self.tree.get_selection()
        if selection.path_is_selected(path) and selection.count_selected_rows() > 1:
            self.hold_selection = True
            self.pending_click = path
            return False
        self.click_row(path)
        return False

    def on_button_release(self, widget, event):
        if event.button == 1 and self.pending_click is not None:
            path = self.pending_click
            self.pending_click = None
            self.hold_selection = False
            self.click_row(path)
        return False

    def click_row(self, path):
        """A plain click: this becomes the only selected row, and its
        objects the canvas selection."""
        it = self.store.get_iter(path)
        kind = self.store[it][COL_KIND]
        item_id = self.store[it][COL_ID]
        selection = self.tree.get_selection()
        selection.unselect_all()
        selection.select_path(path)
        self.anchor_path = path.copy()

        if kind in ("group", "order", "section"):
            ids = self.members(kind, item_id)
            self.select_live(ids)
            name = {"order": "Stitch Order", "section": self.store[it][COL_NAME]}.get(kind, item_id)
            self.show_status(f"Selected {len(ids)} object(s) in “{name}”")
        else:
            select_by_id_live([item_id])
            self.show_status(f"Selected {self.name_of(item_id)}")

    def start_rename(self, path):
        self.text_renderer.set_property("editable", True)
        self.tree.set_cursor(path, self.tree.get_column(0), True)
        return False

    def start_rename_selected(self):
        it = self._selected_iter()
        if it is None or self.store[it][COL_KIND] not in ("group", "section"):
            self.error("Select a group or a Stitch Order section first.")
            return
        self.start_rename(self.store.get_path(it))

    def on_name_edited(self, renderer, path_str, new_text):
        renderer.set_property("editable", False)
        it = self.store.get_iter_from_string(path_str)
        if self.store[it][COL_KIND] == "section":
            self.rename_section(json.loads(self.store[it][COL_ID]), new_text.strip())
            return
        if self.store[it][COL_KIND] != "group":
            return
        old_name = self.store[it][COL_ID]
        new_name = new_text.strip()
        if not new_name or new_name == old_name:
            return
        # Renaming into an existing group's name merges them - merge_names
        # already dedupes per-object, so this is a safe, foreseeable
        # operation, not an error case.

        changes = {}
        for node_id in self.by_name.get(old_name, []):
            changes[node_id] = merge_names(self.by_id[node_id], rename_from=old_name, rename_to=new_name)
        if old_name in self.group_order:
            self.group_order = [new_name if n == old_name else n for n in self.group_order]
        if not self.apply_groups(changes, with_order=True,
                                 extra={'rename_style': [old_name, new_name],
                                        'rename_group': [old_name, new_name]}):
            return
        if old_name in self.item_order:
            moved = self.item_order.pop(old_name)
            kept = self.item_order.get(new_name, [])
            self.item_order[new_name] = kept + [i for i in moved if i not in kept]
        if old_name in self.group_styles:
            self.group_styles.setdefault(new_name, self.group_styles.pop(old_name))
        self.refresh_tree(renamed=(old_name, new_name))
        self.show_status(f"Renamed “{old_name}” to “{new_name}”")

    # -- delete / remove ---------------------------------------------------

    def delete_selected(self):
        rows = self.selected_rows()
        if not rows:
            self.error("Select a group or object first.")
            return
        kinds = {kind for kind, _, _ in rows}
        if "order" in kinds:
            self.clear_stitch_order()
        elif kinds == {"order-object"}:
            self.remove_from_stitch_order([item_id for _, item_id, _ in rows])
        elif kinds == {"section"}:
            self.dissolve_sections([json.loads(item_id) for _, item_id, _ in rows])
        elif kinds == {"group"}:
            self.delete_groups([item_id for _, item_id, _ in rows])
        elif kinds == {"object"}:
            self.remove_objects([(item_id, parent) for _, item_id, parent in rows])
        else:
            self.error("Select only groups, only objects in groups, only objects in Stitch Order, "
                       "or only Stitch Order sections.")

    def delete_groups(self, names):
        ids = {i for name in names for i in self.by_name.get(name, [])}
        title = f"Delete “{names[0]}”?" if len(names) == 1 else f"Delete {len(names)} groups?"
        if not self.confirm(
            title,
            f"Removes {'this group' if len(names) == 1 else 'these groups'} from all {len(ids)} object(s). "
            "The objects themselves aren't affected.",
        ):
            return
        changes = {}
        for node_id in ids:
            remaining = self.by_id[node_id]
            for name in names:
                remaining = merge_names(remaining, remove=name)
            changes[node_id] = remaining
        styled = [n for n in names if n in self.group_styles]
        extra = {'drop_groups': list(names)}
        if styled:
            extra['drop_styles'] = styled
        if not self.apply_groups(changes, extra=extra):
            return
        for name in styled:
            self.group_styles.pop(name, None)
        for name in names:
            self.item_order.pop(name, None)
        self.refresh_tree()
        if len(names) == 1:
            self.show_status(f"Deleted “{names[0]}”")
        else:
            self.show_status(f"Deleted {len(names)} groups")

    def remove_objects(self, pairs):
        """Take each (object id, group name) membership away."""
        changes = {}
        for node_id, group_name in pairs:
            changes[node_id] = merge_names(changes.get(node_id, self.by_id.get(node_id, [])),
                                           remove=group_name)
        if not self.apply_groups(changes):
            return
        expanded = self._expanded_groups()
        self.refresh_tree()
        self._restore_expanded(expanded)
        if len(pairs) == 1:
            self.show_status(f"Removed {self.name_of(pairs[0][0])} from “{pairs[0][1]}”")
        else:
            self.show_status(f"Removed {len(pairs)} object(s) from their groups")

    # -- stitch order (runs the Stitch Order extension) -------------------

    def add_selection_to_stitch_order(self):
        # At the end, not wherever the Add dialog was last set to.
        with open(ADD_SECTION_PENDING_PATH, 'w') as f:
            json.dump({'section': None, 'place': 'end', 'time': time.time()}, f)
        if run_extension_live(ORDER_ADD_ACTION):
            self.show_status("Adding selection to Stitch Order...")
        else:
            try:
                os.remove(ADD_SECTION_PENDING_PATH)
            except OSError:
                pass

    def remove_from_stitch_order(self, ids):
        # Stitch Order's Remove acts on the canvas selection, so an object
        # deleted since the list was read can't be selected and the removal
        # would fail. Read the document first; rows of deleted objects go.
        if self.sync_from_document():
            gone = [i for i in ids if i not in self.stitch_order]
            ids = [i for i in ids if i in self.stitch_order]
            if not ids:
                n = len(gone)
                self.show_status(f"Removed {n} row(s) of object(s) no longer in the drawing")
                return
        self.select_live(ids)
        time.sleep(LIVE_ACTION_PAUSE)
        if run_extension_live(ORDER_REMOVE_ACTION):
            what = self.name_of(ids[0]) if len(ids) == 1 else f"{len(ids)} objects"
            self.show_status(f"Removing {what} from Stitch Order...")

    def reverse_ids(self, rows):
        """The numbered objects the selected Stitch Order rows stand for,
        in stitch order. The Stitch Order row itself means all of them."""
        wanted = set()
        for kind, item_id, _ in rows:
            if kind in ("order", "order-object", "section"):
                wanted.update(self.members(kind, item_id))
        return [i for i in self.stitch_order if i in wanted]

    def reverse_stitch_order(self, rows):
        """Reverse the order of the selected objects among the numbers they
        hold. Everything not selected keeps its number. Each object keeps
        its own section, so sections are then gathered back into blocks
        the same way Stitch Order does it."""
        ids = self.reverse_ids(rows)
        if len(ids) < 2:
            return
        chosen = set(ids)
        slots = [n for n, i in enumerate(self.stitch_order) if i in chosen]
        new = list(self.stitch_order)
        for n, i in zip(slots, reversed(ids)):
            new[n] = i
        sections = {i: self.section_path(i) for i in new}
        new = self.grouped(new, sections)
        if self.set_stitch_order(new, sections):
            self.show_status(f"Reversed the order of {len(ids)} objects")

    def clear_stitch_order(self):
        if not self.stitch_order:
            return
        if not self.confirm("Clear the stitch order?",
                            f"Takes the number off all {len(self.stitch_order)} object(s). "
                            "The objects themselves aren't affected."):
            return
        if run_extension_live(ORDER_CLEAR_ACTION):
            self.show_status("Clearing Stitch Order...")


    # -- stitch order sections ----------------------------------------------

    def section_path(self, node_id):
        return list(self.stitch_sections.get(node_id, []))

    def section_members(self, path):
        """Ids in the section at path (and its subsections), in stitch order."""
        return [i for i in self.stitch_order if self.section_path(i)[:len(path)] == path]

    def grouped(self, ids, sections):
        """ids in the same order, each section gathered into one block where
        it first appears (the same rule stitch_order.py uses)."""
        def arrange(items, depth):
            keys, buckets = [], {}
            for i in items:
                path = sections.get(i, [])
                key = ('section', path[depth]) if len(path) > depth else ('node', i)
                if key not in buckets:
                    buckets[key] = []
                    keys.append(key)
                buckets[key].append(i)
            out = []
            for key in keys:
                out += arrange(buckets[key], depth + 1) if key[0] == 'section' else buckets[key]
            return out
        return arrange(list(ids), 0)

    def order_units(self, rows):
        """The selected Stitch Order rows as units to move or wrap: a section
        (unless a selected section holds it) or an object (unless a selected
        section holds it), in stitch order. Each unit is (ids, its parent
        path): the ids' paths below that parent are kept when it moves."""
        sections = [json.loads(i) for k, i, _ in rows if k == "section"]

        def inside_selected(path):
            return any(path[:len(s)] == s for s in sections)
        units = []
        for s in sections:
            if not any(o != s and s[:len(o)] == o for o in sections):
                units.append((self.section_members(s), s[:-1]))
        for k, i, _ in rows:
            if k == "order-object" and i in self.stitch_order and not inside_selected(self.section_path(i)):
                units.append(([i], self.section_path(i)))
        units = [u for u in units if u[0]]
        units.sort(key=lambda u: self.stitch_order.index(u[0][0]))
        return units

    def moved_sections(self, units, new_parent):
        """{id: new path} for every id in units, moved under new_parent."""
        return {i: new_parent + self.section_path(i)[len(parent):]
                for ids, parent in units for i in ids}

    def order_with(self, sections_changed, ids=None):
        """The stitch order (or ids) and the sections, with these changes,
        sections gathered into blocks."""
        sections = dict(self.stitch_sections)
        sections.update(sections_changed)
        sections = {i: p for i, p in sections.items() if p}
        return self.grouped(ids if ids is not None else self.stitch_order, sections), sections

    def new_section(self, rows):
        """Wrap the selected Stitch Order rows in a new section, at the place
        of the first one, then start renaming it."""
        units = self.order_units(rows)
        if not units:
            self.show_status("Select objects or sections in Stitch Order first")
            return
        parent = units[0][1]
        for _, p in units[1:]:
            n = 0
            while n < min(len(parent), len(p)) and parent[n] == p[n]:
                n += 1
            parent = parent[:n]
        siblings = {self.section_path(i)[len(parent)] for i in self.stitch_order
                    if self.section_path(i)[:len(parent)] == parent and len(self.section_path(i)) > len(parent)}
        name, n = NEW_SECTION_NAME, 2
        while name in siblings:
            name, n = f"{NEW_SECTION_NAME} {n}", n + 1
        new_path = parent + [name]
        moving = [i for ids, _ in units for i in ids]
        first = self.stitch_order.index(moving[0])
        rest = [i for i in self.stitch_order if i not in moving]
        at = first - sum(1 for i in self.stitch_order[:first] if i in moving)
        changed = {i: new_path + self.section_path(i)[len(p):] for ids, p in units for i in ids}
        ids, sections = self.order_with(changed, rest[:at] + moving + rest[at:])
        if not self.set_stitch_order(ids, sections, expand=json.dumps(new_path)):
            return
        it = self.find_row("section", json.dumps(new_path))
        if it is not None:
            path = self.store.get_path(it)
            self.tree.expand_to_path(path)
            self.tree.get_selection().unselect_all()
            self.tree.get_selection().select_path(path)
            GLib.idle_add(self.start_rename, path)
        self.show_status(f"New section with {len(moving)} object(s); type its name")

    def rename_section(self, path, new_name):
        if not new_name or new_name == path[-1]:
            return
        new_path = path[:-1] + [new_name]
        changed = {i: new_path + self.section_path(i)[len(path):] for i in self.section_members(path)}
        ids, sections = self.order_with(changed)
        expanded = {json.dumps(new_path) if e == json.dumps(path) else e for e in self._expanded_groups()}
        if self.set_stitch_order(ids, sections):
            self._restore_expanded(expanded)
            self.show_status(f"Renamed section “{path[-1]}” to “{new_name}”")

    def dissolve_sections(self, paths):
        """Take these sections away; their objects keep their place and
        numbers, one level up."""
        changed = {}
        for path in sorted(paths, key=len, reverse=True):
            for i in self.section_members(path):
                cur = changed.get(i, self.section_path(i))
                if cur[:len(path)] == path:
                    changed[i] = path[:-1] + cur[len(path):]
        ids, sections = self.order_with(changed)
        if self.set_stitch_order(ids, sections):
            what = f"“{paths[0][-1]}”" if len(paths) == 1 else f"{len(paths)} sections"
            self.show_status(f"Dissolved {what}; its objects keep their numbers")

    def add_selection_to_section(self, path):
        with open(ADD_SECTION_PENDING_PATH, 'w') as f:
            json.dump({'section': path, 'time': time.time()}, f)
        if run_extension_live(ORDER_ADD_ACTION):
            self.show_status(f"Adding selection to section “{path[-1]}”...")
        else:
            try:
                os.remove(ADD_SECTION_PENDING_PATH)
            except OSError:
                pass

    def find_row(self, kind, item_id):
        def walk(it):
            while it is not None:
                if self.store[it][COL_KIND] == kind and self.store[it][COL_ID] == item_id:
                    return it
                found = walk(self.store.iter_children(it))
                if found is not None:
                    return found
                it = self.store.iter_next(it)
            return None
        return walk(self.store.get_iter_first())

    # -- drag and drop -------------------------------------------------------

    def on_drag_begin(self, widget, context):
        self.pending_click = None
        self.drag_rows = self.selected_rows()
        self.drag_y = None
        GLib.timeout_add(50, self.drag_scroll)

    def on_drag_end(self, widget, context):
        self.drag_rows = []
        self.drag_y = None
        self.hold_selection = False

    def drag_scroll(self):
        """Scroll the list while a drag waits near its top or bottom."""
        if not self.drag_rows:
            return False
        if self.drag_y is not None:
            adj = self.tree.get_vadjustment()
            height = self.tree.get_allocated_height()
            if self.drag_y < DRAG_SCROLL_EDGE:
                adj.set_value(max(adj.get_lower(), adj.get_value() - DRAG_SCROLL_STEP))
            elif self.drag_y > height - DRAG_SCROLL_EDGE:
                adj.set_value(min(adj.get_upper() - adj.get_page_size(),
                                  adj.get_value() + DRAG_SCROLL_STEP))
        return True

    @staticmethod
    def copy_wanted():
        """Ctrl held: add an object to the group it is dropped on and keep it
        in its own group too."""
        display = Gdk.Display.get_default()
        pointer = display.get_default_seat().get_pointer()
        _, _, _, mask = display.get_default_screen().get_root_window().get_device_position(pointer)
        return bool(mask & Gdk.ModifierType.CONTROL_MASK)

    def drop_plan(self, x, y):
        """What dropping the dragged rows here would do, as (what, value,
        highlight path, highlight position), or None where they can't go."""
        rows = self.drag_rows
        kinds = {kind for kind, _, _ in rows}
        if kinds <= {"order-object", "section"}:
            kinds = {"order-object"}
        if len(kinds) != 1:
            return None
        kind = kinds.pop()
        dest = self.tree.get_dest_row_at_pos(x, y)
        before = dest is not None and dest[1] in (BEFORE, Gtk.TreeViewDropPosition.INTO_OR_BEFORE)
        dest_kind = self.store[dest[0]][COL_KIND] if dest else None

        if kind in ("order-object", "section"):
            return self.order_drop_plan(rows, dest)

        if kind == "group":
            names = self.ordered_group_names()
            if dest is None:
                at, path, pos = len(names), Gtk.TreePath(len(names)), AFTER
            elif dest_kind in ("order", "order-object", "section"):
                at, path, pos = 0, Gtk.TreePath(1), BEFORE
            else:
                top = Gtk.TreePath(dest[0][0])
                index = top[0] - 1  # row 0 is Stitch Order
                if dest_kind == "group" and before:
                    at, path, pos = index, top, BEFORE
                else:
                    at, path, pos = index + 1, top, AFTER
            if path[0] > len(names):
                path = Gtk.TreePath(len(names))
            moving = [n for n in names if n in {r[1] for r in rows}]
            rest = [n for n in names if n not in moving]
            at -= sum(1 for n in names[:at] if n in moving)
            return ("groups", rest[:at] + moving + rest[at:], path, pos)

        if kind == "object":
            if dest is None or dest_kind not in ("group", "object"):
                return None
            top = Gtk.TreePath(dest[0][0])
            target = self.store[top][COL_ID]
            if all(parent == target for _, _, parent in rows):
                # Up or down inside its own group: change the list order.
                if dest_kind != "object":
                    return None
                path = dest[0]
                members = self.group_members(target)
                at = path[1] if before else path[1] + 1
                ids = {r[1] for r in rows}
                moving = [i for i in members if i in ids]
                rest = [i for i in members if i not in ids]
                at -= sum(1 for i in members[:at] if i in ids)
                return ("items", (target, rest[:at] + moving + rest[at:]), path,
                        BEFORE if before else AFTER)
            return ("move", target, top, INTO)
        return None

    def order_drop_plan(self, rows, dest):
        """Dropping Stitch Order objects and sections here: ("order", (ids,
        sections), highlight path, highlight position), or None."""
        if dest is None:
            return None
        path, pos = dest
        dest_kind, dest_id = self.store[path][COL_KIND], self.store[path][COL_ID]
        order = self.stitch_order
        if dest_kind == "order":
            parent = []
            at = 0 if pos in (BEFORE, INTO) or self.tree.row_expanded(path) else len(order)
            show = BEFORE if at == 0 else AFTER
        elif dest_kind == "order-object":
            parent = self.section_path(dest_id)
            at = order.index(dest_id) + (0 if pos in (BEFORE, INTO) else 1)
            show = BEFORE if pos in (BEFORE, INTO) else AFTER
        elif dest_kind == "section":
            sec = json.loads(dest_id)
            members = self.section_members(sec)
            if not members:
                return None
            first, last = order.index(members[0]), order.index(members[-1])
            if pos == BEFORE:
                parent, at, show = sec[:-1], first, BEFORE
            elif pos == AFTER and not self.tree.row_expanded(path):
                parent, at, show = sec[:-1], last + 1, AFTER
            elif pos == AFTER:
                parent, at, show = sec, first, AFTER          # first in the open section
            else:
                parent, at, show = sec, last + 1, Gtk.TreeViewDropPosition.INTO_OR_AFTER
        else:
            return None
        units = self.order_units(rows)
        if not units:
            return None
        for k, i, _ in rows:          # a section can't go inside itself
            if k == "section" and parent[:len(json.loads(i))] == json.loads(i):
                return None
        moving = [i for ids, _ in units for i in ids]
        rest = [i for i in order if i not in moving]
        at -= sum(1 for i in order[:at] if i in moving)
        ids, sections = self.order_with(self.moved_sections(units, parent), rest[:at] + moving + rest[at:])
        return ("order", (ids, sections), path, show)


    def on_drag_motion(self, widget, context, x, y, time_):
        self.drag_y = y
        plan = self.drop_plan(x, y)
        if plan is None:
            self.tree.set_drag_dest_row(None, BEFORE)
            Gdk.drag_status(context, 0, time_)
            return True
        self.tree.set_drag_dest_row(plan[2], plan[3])
        copy = plan[0] == "move" and self.copy_wanted()
        Gdk.drag_status(context, Gdk.DragAction.COPY if copy else Gdk.DragAction.MOVE, time_)
        return True

    def on_drag_drop(self, widget, context, x, y, time_):
        plan = self.drop_plan(x, y)
        copy = plan is not None and plan[0] == "move" and self.copy_wanted()
        rows = list(self.drag_rows)
        Gtk.drag_finish(context, plan is not None, False, time_)
        if plan is not None:
            # After the drag has let go of the pointer.
            GLib.idle_add(self.apply_drop, plan, rows, copy)
        return True

    def apply_drop(self, plan, rows, copy):
        what, value = plan[0], plan[1]
        expanded = self._expanded_groups()
        if what == "order":
            ids, sections = value
            if ids != self.stitch_order or sections != self.stitch_sections:
                self.set_stitch_order(ids, sections)
        elif what == "groups":
            if value != self.ordered_group_names():
                self.group_order = value
                if not self.apply_groups({}, with_order=True):
                    return False
                self.refresh_tree()
                self._restore_expanded(expanded)
                self.show_status("Group order changed")
        elif what == "items":
            name, ids = value
            if ids != self.group_members(name):
                if not self.apply_groups({}, extra={'item_order': {name: ids}}):
                    return False
                self.item_order[name] = list(ids)
                self.refresh_tree()
                self._restore_expanded(expanded)
                self.show_status(f"Order of objects in “{name}” changed")
        elif what == "move":
            self.move_objects(rows, value, copy, expanded)
        return False

    def set_stitch_order(self, ids, sections=None, expand=None):
        """Renumber in this order through Stitch Order's hidden Reorder
        action; with sections ({id: path}), every object's section is set
        too. expand: a row id to open after the redraw. True when sent."""
        rec = {'ids': ids, 'time': time.time()}
        if sections is not None:
            rec['sections'] = {i: sections.get(i, []) for i in ids}
        with open(ORDER_PENDING_PATH, 'w') as f:
            json.dump(rec, f)
        if not run_extension_live(ORDER_REORDER_ACTION):
            try:
                os.remove(ORDER_PENDING_PATH)
            except OSError:
                pass
            return False
        # The record Stitch Order leaves will confirm this; show it now.
        expanded = self._expanded_groups() | ({expand} if expand else set())
        self.stitch_order = list(ids)
        if sections is not None:
            self.stitch_sections = {i: p for i, p in sections.items() if p}
        self.refresh_tree()
        self._restore_expanded(expanded)
        self.show_status("Stitch order changed")
        return True

    def apply_groups(self, changes, with_order=False, extra=None):
        """Write new group lists ({id: [name, ...]}) and, if asked, the
        group order into the open document in one step (one undo), then
        update this window's model to match. extra holds style requests
        for group_apply.py (see its docstring)."""
        changes = {i: names for i, names in changes.items() if names != self.by_id.get(i, [])}
        if not changes and not with_order and not extra:
            return True
        updated = dict(self.by_id)
        updated.update(changes)
        self.by_id = updated
        self.rebuild_by_name()
        rec = {'members': changes, 'time': time.time()}
        rec.update(extra or {})
        if with_order:
            rec['order'] = self.ordered_group_names()
        with open(GROUP_APPLY_PENDING_PATH, 'w') as f:
            json.dump(rec, f)
        before = self._mtime(self.snapshot_path)
        if run_extension_live(GROUP_APPLY_ACTION):
            # group_apply.py leaves the document's groups after the change:
            # take them as the model, so objects deleted on the canvas drop
            # out. The caller redraws the rows.
            snap = self.read_snapshot(since=before)
            if snap is not None:
                self.take_snapshot(snap)
            return True
        try:
            os.remove(GROUP_APPLY_PENDING_PATH)
        except OSError:
            pass
        return False

    def move_objects(self, rows, target, copy, expanded):
        changes = {}
        for _, node_id, source in rows:
            if source == target and not copy:
                continue
            old = self.by_id.get(node_id, [])
            if copy or source is None:
                new = merge_names(old + [target])
            else:
                new = merge_names(old, rename_from=source, rename_to=target)
            if new != old:
                changes[node_id] = new
        if not self.apply_groups(changes):
            return
        self.refresh_tree()
        self._restore_expanded(expanded | {target})
        verb = "Added" if copy else "Moved"
        self.show_status(f"{verb} {len(changes)} object(s) to “{target}”")

    def group_style(self, name, request):
        """Set, reapply or clear a group's fill and stroke. Set takes them
        from the object selected on the canvas; group_apply.py does the work
        and leaves the new styles for poll_assign."""
        if not self.apply_groups({}, extra={request: name}):
            self.show_status("Could not reach Inkscape")
            return
        if request == 'clear_style':
            self.group_styles.pop(name, None)
            self.show_status(f"“{name}” has no style now; its objects keep theirs")
        elif request == 'reapply_style':
            self.show_status(f"Style of “{name}” put on its objects again")
        else:
            self.show_status(f"Style of “{name}” set from the selection")

    # -- context menu / keyboard -------------------------------------------

    def show_context_menu(self, event):
        """The menu acts on every selected row. Right-clicking a row that
        isn't selected selects just that row first."""
        path_info = self.tree.get_path_at_pos(int(event.x), int(event.y))
        if path_info is None:
            return
        path = path_info[0]
        selection = self.tree.get_selection()
        if not selection.path_is_selected(path):
            selection.unselect_all()
            selection.select_path(path)
            self.anchor_path = path.copy()
        rows = self.selected_rows()
        kinds = {kind for kind, _, _ in rows}
        single = len(rows) == 1
        kind, item_id, parent = rows[0]
        menu = Gtk.Menu()

        def add(label, callback):
            item = Gtk.MenuItem(label=label)
            item.connect("activate", lambda w: callback())
            menu.append(item)

        if kinds <= {"order", "order-object", "section"}:
            if single and kind == "section":
                sec = json.loads(item_id)
                add(f"Add Selection to “{sec[-1]}”", lambda: self.add_selection_to_section(sec))
            add("Add Selection to Stitch Order", self.add_selection_to_stitch_order)
            menu.append(Gtk.SeparatorMenuItem())
            rev = self.reverse_ids(rows)
            if len(rev) > 1:
                add("Reverse Order" if "order" in kinds else f"Reverse Order of {len(rev)}",
                    lambda: self.reverse_stitch_order(rows))
                menu.append(Gtk.SeparatorMenuItem())
            if "order" in kinds:
                add("Clear Stitch Order", self.clear_stitch_order)
            else:
                add("New Section from Selected Rows", lambda: self.new_section(rows))
                if single and kind == "section":
                    add("Rename Section", lambda: self.start_rename(path))
                if kinds == {"section"}:
                    secs = [json.loads(i) for _, i, _ in rows]
                    add("Dissolve Section" if single else f"Dissolve {len(secs)} Sections",
                        lambda: self.dissolve_sections(secs))
                ids = [i for k, i, _ in rows if k == "order-object"]
                if ids and kinds == {"order-object"}:
                    menu.append(Gtk.SeparatorMenuItem())
                    add("Remove from Stitch Order" if single else f"Remove {len(ids)} from Stitch Order",
                        lambda: self.remove_from_stitch_order(ids))
        elif kinds == {"group"}:
            if single:
                add(f"Add Selection to “{item_id}”", lambda: self.assign_selection_to(item_id))
                menu.append(Gtk.SeparatorMenuItem())
                add("Set Style from Selection", lambda: self.group_style(item_id, 'set_style'))
                if item_id in self.group_styles:
                    add("Reapply Style", lambda: self.group_style(item_id, 'reapply_style'))
                    add("Clear Style", lambda: self.group_style(item_id, 'clear_style'))
                menu.append(Gtk.SeparatorMenuItem())
                add("Rename", lambda: self.start_rename(path))
                menu.append(Gtk.SeparatorMenuItem())
                add("Delete Group", lambda: self.delete_groups([item_id]))
            else:
                names = [i for _, i, _ in rows]
                add(f"Delete {len(names)} Groups", lambda: self.delete_groups(names))
        elif kinds == {"object"}:
            if single:
                add(f"Add Selection to “{parent}”", lambda: self.assign_selection_to(parent))
                menu.append(Gtk.SeparatorMenuItem())
                add(f"Remove from “{parent}”", lambda: self.remove_objects([(item_id, parent)]))
            else:
                pairs = [(i, g) for _, i, g in rows]
                add(f"Remove {len(pairs)} from Their Groups", lambda: self.remove_objects(pairs))

        self._append_isolate_items(menu, rows)
        menu.show_all()
        menu.popup_at_pointer(event)

    def _append_isolate_items(self, menu, rows):
        menu.append(Gtk.SeparatorMenuItem())
        word = "this" if len(rows) == 1 else "these"
        for label, which, this_value, other_value in (
                ("Hide", 'hidden', False, True), ("Show", 'hidden', True, False),
                ("Lock", 'locked', False, True), ("Unlock", 'locked', True, False)):
            item = Gtk.MenuItem(label=f"{label} all but {word}")
            item.connect("activate", lambda w, a=which, b=this_value, c=other_value:
                         self.isolate_state(rows, a, b, c))
            menu.append(item)

    def on_key_press(self, widget, event):
        keyname = Gdk.keyval_name(event.keyval)
        if keyname in ("Delete", "BackSpace"):
            self.delete_selected()
            return True
        if event.state & (Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.CONTROL_MASK):
            return False
        if keyname in ("Left", "KP_Left", "Right", "KP_Right", "Page_Up", "KP_Page_Up",
                       "Page_Down", "KP_Page_Down"):
            self.navigate(keyname.replace("KP_", ""))
            return True
        return False

    def navigate(self, key):
        """Left: close an open row, else go to its parent. Right: open a
        closed row. Page Down / Page Up: the next / previous visible group,
        Stitch Order or section."""
        path, _ = self.tree.get_cursor()
        if path is None:
            return
        it = self.store.get_iter(path)
        has_rows = self.store.iter_has_child(it)
        if key == "Left":
            if has_rows and self.tree.row_expanded(path):
                self.tree.collapse_row(path)
            elif path.get_depth() > 1:
                parent = path.copy()
                parent.up()
                self.move_cursor_to(parent)
        elif key == "Right":
            if has_rows and not self.tree.row_expanded(path):
                self.tree.expand_row(path, False)
        else:
            # Next / previous visible row that holds rows: a group, Stitch
            # Order, or a section whose parent is open.
            rows = self.visible_container_paths()
            here = path.get_indices()
            if key == "Page_Down":
                after = [r for r in rows if r.get_indices() > here]
                target = after[0] if after else None
            else:
                before = [r for r in rows if r.get_indices() < here]
                target = before[-1] if before else None
            if target is not None:
                self.move_cursor_to(target)

    def visible_container_paths(self):
        """Paths of the visible rows that hold rows, top to bottom."""
        out = []

        def walk(it):
            while it is not None:
                path = self.store.get_path(it)
                if self.store[it][COL_KIND] in ("group", "order", "section"):
                    out.append(path)
                if self.tree.row_expanded(path):
                    walk(self.store.iter_children(it))
                it = self.store.iter_next(it)
        walk(self.store.get_iter_first())
        return out

    def move_cursor_to(self, path):
        self.tree.set_cursor(path, None, False)
        self.tree.scroll_to_cell(path, None, False, 0, 0)
        self.anchor_path = path.copy()


def main():
    if len(sys.argv) < 2:
        print("usage: expanded_groups_panel.py <snapshot.json> [inkscape pid]", file=sys.stderr)
        sys.exit(1)

    with open(sys.argv[1]) as f:
        snapshot = json.load(f)

    try:
        inkscape_pid = int(sys.argv[2])
    except (IndexError, ValueError):
        inkscape_pid = None
    ExpandedGroupsPanel(snapshot.get('by_name', {}), snapshot.get('by_id', {}),
                        snapshot.get('states', {}), snapshot.get('stitch_order', []),
                        inkscape_pid, snapshot.get('group_order', []), snapshot.get('labels', {}),
                        group_styles=snapshot.get('group_styles', {}),
                        item_order=snapshot.get('item_order', {}),
                        stitch_sections=snapshot.get('stitch_sections', {}))
    Gtk.main()


if __name__ == '__main__':
    main()

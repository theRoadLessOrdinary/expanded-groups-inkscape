
## Notes copied from Claude memory (2026-12-06)

## project_expanded_groups_inkscape

Pre-existing Inkscape extension at
`~/.var/app/org.inkscape.Inkscape/config/inkscape/extensions/ExpandedGroups/`,
built 2026-08-14/15 (predates this memory entry - a real gap; it wasn't
recorded anywhere, which led directly to reinventing an inferior parallel
version from scratch on 2026-08-31 before the user pointed out it already
existed). Git repo, pushed to
[theRoadLessOrdinary/expanded-groups-inkscape](https://github.com/theRoadLessOrdinary/expanded-groups-inkscape).

**What it does:** lets you select scattered, non-adjacent objects across
an Inkscape document and tag them with one or more shared group names -
without moving them or using native `<g>` grouping. An object can belong
to any number of groups. Re-select any group's exact membership later
with one click.

**How to apply:** if a future task wants "tag/group objects across an
Inkscape document, multi-membership, re-selectable" - this is that tool.
Check here first; don't rebuild the underlying mechanism.

**Architecture (the reasons this works cleanly, learned the hard way by
building a worse parallel version first):**
- Membership stored as a `trlo:group` attribute (`|`-separated names)
  directly on each object - part of the document itself, not a side
  file. Survives Save, travels with the file, no separate state to
  desync. (Note: the namespace prefix serializes as `ns0:` rather than
  `trlo:` when writing a document whose root never declared the `trlo:`
  namespace - cosmetic only, since the code's own XPath queries match by
  namespace URI, not prefix string, so this doesn't affect function.)
- ALL live mutation (select, rename, remove) goes through Inkscape's own
  D-Bus Actions interface (`org.inkscape.Inkscape` /
  `/org/inkscape/Inkscape`, `org.gtk.Actions.Activate`) - `select-by-id`
  and `object-set-attribute` - landing in Inkscape's in-memory document,
  so it's tracked by undo/unsaved-changes correctly. Never writes the
  SVG file directly.
- Every installed extension's `.inx` id becomes a GAction on that same
  D-Bus interface automatically, dots/underscores turned into **hyphens**
  (e.g. `.inx` id `trlo.assign_group` → action `trlo.assign-group`). This
  makes any installed extension externally triggerable - [[project_inkscape_cut_along_shape]]-style
  extensions weren't found in the action list purely because of this
  case mismatch, not because they're unreachable.
- The browse/rename/delete panel launches as a TRUE double-fork detached
  process (`os.fork()` twice + `setsid()`), not `subprocess.Popen` -
  avoids a `ResourceWarning` at the launcher's exit that Inkscape
  surfaces as its own "script produced additional output" dialog.
- The launcher module (`expanded_groups_data.py`) deliberately never
  imports `gi`/GTK - importing it emits a `PyGIDeprecationWarning` on
  stderr, and Inkscape treats ANY stderr from an effect script as reason
  to pop that same dialog. Confirmed consequence: dismissing that dialog
  resets whatever live canvas selection was just set. GTK-touching code
  lives only in `expanded_groups_dbus.py`, imported by the panel/assign
  scripts, never the launcher.
- GTK3 (not PyQt5) - already part of Inkscape's own bundled Python since
  Inkscape is a GTK3 app itself, so a panel written in it runs as an
  ordinary subprocess of Inkscape's own interpreter. PyQt5 isn't
  installed there, and launching a PyQt5 panel would need
  `flatpak-spawn --host` to escape the sandbox onto the real host Python
  - which failed outright: Inkscape's flatpak isn't granted
  `--talk-name=org.freedesktop.Flatpak` permission at all.

**2026-08-31 session:** rewrote `expanded_groups_panel.py`'s UI from a
flat 2-column list (Name/Count + separate Apply/Rename/Remove buttons)
into a native-layers-style `Gtk.TreeStore` tree - group rows expand to
show member object rows, click-to-select (group or single object),
double-click/toolbar/context-menu inline rename, delete via
confirmation dialog. Deliberately no drag-and-drop, no nested groups
(explicit user call: "skip drag/drop, no need for nesting, tree
interface is enough"). `assign_group.py` (the create/add-to-group flow)
and the underlying data/D-Bus modules were left untouched.

Verified live (isolated Xvfb display, real rojas.svg-derived test data):
click-to-select on both group and object rows, expand/collapse, delete
(with live D-Bus mutation confirmed via Inkscape's own status bar) all
confirmed working end-to-end. Inline rename could NOT be verified in
that test environment specifically - typed keyboard input never reached
either the new rename editor OR the pre-existing, unmodified
`assign_group.py` name-entry dialog, a systemic pattern (2/2 text-entry
attempts failed while every click-based interaction succeeded) pointing
at a keyboard-focus-routing limitation of a bare Xvfb with no window
manager, not a code bug - but genuinely unverified, worth trying for
real before trusting.

**As of this session:** `expanded_groups_panel.py` has an uncommitted
working-tree change (the tree rewrite) - not yet committed/pushed,
per standing instruction to always confirm before git commit/push.

A separate, inferior parallel implementation (`~/.var/app/org.inkscape.Inkscape/config/inkscape/extensions/virtual-groups/`,
JSON-file-based, not undo-tracked) was built from scratch earlier in
this same 2026-08-31 session before ExpandedGroups was discovered. It
was removed after the fact; a backup sits at
`/media/william/8TB-DRIVE/Projects-claude/inkscape-virtual-groups/_retired-superseded-by-ExpandedGroups-20260831/`.


## Index summary (moved from MEMORY.md 2026-10-08)

ExpandedGroups Inkscape extension: canonical tool for tagging non-adjacent objects into named virtual groups; check here before building anything similar.

2026-10-19 (v3.6.1): visibility column now uses Adwaita view-reveal/view-conceal-symbolic (an eye). The old object-visible/hidden names resolved to the user's Ars-Dark-Icons theme, which is not an eye. Committed and pushed.

2026-10-19 (v3.7.0): the window has a first row "Stitch Order" listing objects numbered by the Stitch Order extension (trlo:stitch_order), in sewing order. It selects, hides and locks like a group. Right-click: Add Selection / Remove / Clear, which run the stitch-order extension live over D-Bus (maps-edge.stitch-order-*.noprefs). stitch_order.py writes /tmp/stitch_order_last.json after each change and the window polls it. Tested off-screen without clicks (clicks would reach the live Inkscape over D-Bus). Flatpak /tmp is shared between instances of the app, so test runs write into the live Inkscape temp folder. Uncommitted. See [[project-inkscape-stitch-order]].

2026-10-19 (v3.7.1): window closes when Inkscape exits, same scheme as the Tool Panel (launcher find_inkscape_pid, passed as argv[2]; window polls os.kill(pid,0) every 500 ms in poll_assign). Tested with a stand-in process in the sandbox (needs PYTHONPATH=/app/share/inkscape/extensions when run by hand). Committed 32c88de (with the Stitch Order entry), not pushed. Backup ~/.claude/backups/ExpandedGroups-20261019-close/.

2026-10-19: 32c88de pushed.

2026-10-19 (v3.8.0): Shift+click (or Ctrl+click) in the window adds or removes a row; the canvas selection becomes the union of all selected rows (tree in MULTIPLE mode; a plain click sets the single row itself). Rename/Delete act on the first selected row. Tested off-screen with select_by_id_live stubbed (synthetic clicks). Committed 6d33804, pushed.

2026-10-19 (v3.9.0): drag and drop, per user "all": drag inside Stitch Order to reorder (writes /tmp/stitch_order_pending.json, runs Stitch Order's hidden Reorder action maps-edge.stitch-order-reorder.noprefs, new stitch_order_reorder.inx with effects-menu hidden="true"); drag groups to reorder (saved on root svg as trlo:group_order; undragged groups follow alphabetically); drag an object onto another group to move it, Ctrl+drop to add and keep. Multi-row drag works (press on a selected row holds the selection until release). Found and fixed an old bug: object-set-attribute took "{namespace}group" literally and saved a broken attribute (the 2026-09-25 blackbird "corruption" was this, not a race). All group writes (rename, delete, remove, move, order) now go through a hidden extension group_apply.py (trlo.group-apply.noprefs) reading /tmp/expanded_groups_pending_apply.json; one undo step each. No saved user files had the broken attribute. Tested on Xvfb with a tagged test Inkscape (panel harness overrides expanded_groups_dbus.DBUS_NAME/PATH; harness in ~/.var/app/org.inkscape.Inkscape/cache/egdrag): saved file correct with ns0: prefix. Committed and pushed 2026-10-19 with the fork-warning fix.

2026-10-19 (v3.10.0): per user "shift+click doesn't have the desired effect. Unable to right-click on multiple selected": Shift+click now selects a range from the last clicked row (Ctrl+Shift adds the range), Ctrl+click toggles one row. Right-click no longer collapses the selection (handler returns True), and the menu and Delete act on all selected rows (Remove N from Stitch Order, Remove N from Their Groups, Delete N Groups, Hide/Show/Lock/Unlock all but these). Tested on Xvfb with stubs. Committed and pushed 2026-10-20.

2026-10-19 (v3.11.0): rows show the Inkscape label, falling back to the id (Stitch Order rows and group object rows, plus status messages). Labels come from the launcher snapshot (scan_labels) and from the records Assign To Group and stitch_order.py write (both now include 'labels'). A label changed in Inkscape while the window is open is not seen until reopen. Tested. Committed and pushed 2026-10-20.

2026-10-19 (v3.12.0): clicking the eye or lock on one of several selected rows applies to all selected rows (the clicked row decides on/off); the selection is kept after the toggle. Clicking an unselected row's icon still affects only that row. Tested. Committed and pushed 2026-10-20.

2026-10-20 (v3.13.0): refresh_tree keeps the selected and expanded rows (rename carries them to the new name; an object moved to another group stays selected there). Tested. Committed and pushed 2026-10-20.

**2026-10-21: v3.13.1, taskbar grouping (user request):** expanded_groups_panel.py sets the same Inkscape window class as the Map's Edge Tools panel (prgname org.inkscape.Inkscape, program class Inkscape) so it groups under the Inkscape taskbar icon. Also applied to assign_group.py (Assign To Expanded Group dialog). Verified on Xvfb; committed bf32e09 and pushed 2026-10-21; panel must be reopened to take effect. Rule: any of our extensions that opens its own window should set this window class.

**2026-10-23 pushed:** 625a712 (embed in host window, groups_snapshot hidden extension, run_extension_live timeout GLib.MAXINT). No Claude lines. Clean.

**2026-10-23 (v3.15.0): group styles (user request "style by group").** Right-click a group: Set Style from Selection (fill + stroke family taken from the selected canvas object; native group gives its first shape's style), Reapply Style, Clear Style. Stored on root svg as trlo:group_styles (JSON). User decisions: objects joining a styled group get its style (assign_group.py and group_apply.py); multi-group conflict = last applied wins; removal keeps the style. Rename moves the style, delete drops it. group_apply.py writes /tmp/expanded_groups_styles.json, the window polls it. Tool Panel's embedded list gets group_styles from the snapshot. Tested on copies (TMPDIR override so the live panel's /tmp files are untouched) and off-screen panel menu test. Committed 5ff5109 and pushed 2026-10-23. Needs the Expanded Groups window / Tool Panel reopened.

2026-10-23 (v3.16.0): group styles compensate for scaling (user request). stroke-width, stroke-dasharray, stroke-dashoffset stored in document user units as seen on the page (times the source composed_transform scale, sqrt|det|) and divided by each target shape's scale on apply. Bare numbers = user units (unittouu would treat them as px). Percentages/keywords left alone. Tested on copies. Committed 54df039, pushed 2026-10-23.

2026-10-24 (v3.17.0): toolbar button "Highlight Selected" (magnifier icon, after Delete) selects the list rows of the objects selected on the canvas, including objects inside a selected native group, expanding their groups. New hidden extension selection_report.py/.inx (trlo.selection-report.noprefs) writes the canvas selection to /tmp/expanded_groups_selection.json. Window default width 320 -> 360 so the button fits. Tested off-screen with D-Bus stubbed (test harness at ~/.var/app/org.inkscape.Inkscape/cache/hltest/hltest.py). Testing gotcha: flatpak run ignores a DISPLAY set inside the sandbox command; pass it to flatpak itself or the window lands on the real screen. Committed fa86287 and pushed 2026-10-24; user confirmed it works after an Inkscape restart (new .inx files need a restart). Backup ~/.claude/backups/ExpandedGroups-20261024-highlight/.

2026-10-24 (v3.18.x, uncommitted): UI: 16px right margin column for the scrollbar, red locked / green unlocked icons, symbolic toolbar and row icons drawn in the theme text color (Ars-Dark icons were invisible on the light fallback theme), small trash icon; Tool Panel window width 360 -> 430.

2026-10-24 (v3.19.0, uncommitted): drag an object row within its own group to reorder it. List order only (user: "list only"; drawing order unchanged), no reordering between groups (move/Ctrl-add drops unchanged). Stored on root svg as trlo:item_order JSON {group: [ids]} via group_apply.py (one undo step); rename carries it, delete drops it, stale ids pruned. tool_panel_window.py passes item_order to the embedded list. Tested on Xvfb :97 with the egdrag harness. Panel can't see Inkscape undo (same as other drags). Backup ~/.claude/backups/ExpandedGroups-20261024-itemorder.

2026-10-24 (v3.19.1, uncommitted): stale rows fix (user: deleted objects stayed in the list and couldn't be deleted). Cause: list loads once and never sees canvas deletes; Stitch Order Remove needs a canvas selection so a deleted object's row could never be removed. Now group_apply.py saves a fresh groups snapshot after every write and the list reloads from it; standalone window got a Refresh button; Browse Groups when already open re-reads the document; Stitch Order remove reads the document first and drops missing ids silently. Testing gotcha: Flatpak instances share /tmp, so test harnesses must set their own TMPDIR (egstale harness does; egdrag wrote fake stitch_order_last.json ids r3,r1,r2 into the live /tmp on 2026-10-24, harness then fixed). Backup ~/.claude/backups/ExpandedGroups-20261024-staleentries.

2026-10-24 (v3.19.2, uncommitted): joining objects take on the group's state (user picked this over a "mixed" icon). Group eye/lock icons are computed as "all members hidden/locked", so adding a visible object flipped the icon. Now if every existing member is hidden (display:none) or locked (sodipodi:insensitive), the joiner is hidden/locked too; mixed/empty/new groups leave it alone. Covers Add Selection (assign_group.py) and drag move / Ctrl-add (group_apply.py). Ctrl-add side effect: the object also shows hidden in its old group. Harness ~/.var/app/org.inkscape.Inkscape/cache/egjoin. Backup ~/.claude/backups/ExpandedGroups-20261024-joinstate.

2026-10-24: all of 3.18.x through 3.19.2 committed in one commit and pushed (with maps-edge-panel and snowflake-stitching commits); the "uncommitted" notes above are now out of date.

**2026-10-25: Add Selection drills into Inkscape groups** (user request). assign_group.py `expand_groups()`: each selected `<g>` is replaced by every shape inside it, through nested groups; groups themselves are never added; duplicates dropped. Covers the menu Assign, the panel's Assign and "Add Selection to <group>" (all run assign_group.py). Tested in the Flatpak Python with TMPDIR pointed at a test folder: selection g1 (r1 + nested g2 with r2, r3) + r4 + r2 gave r1, r2, r3, r4 tagged, g1/g2 untouched. Backup `~/.claude/backups/expanded-groups-drilldown-20261025/`. Uncommitted. The "clicking the entry does nothing" report was the same issue (only the Inkscape group had been added); user considers it covered by this fix.

2026-10-26: keyboard navigation in the Groups list (user spec): Left closes an open row, else moves to its parent (repeatable up the tree); Right opens a closed row, else nothing; Page Down / Page Up move to the next / previous top-level row (group or Stitch Order). Up/Down left to GTK. Shift/Ctrl combos left to GTK. navigate()/move_cursor_to() in expanded_groups_panel.py. Tested off-screen with key events. Uncommitted.
2026-10-26: Page Down/Up now stop at every VISIBLE container row (group, Stitch Order, section whose parents are open), per user "only if visible". Tested. Uncommitted.
2026-10-26: keyboard nav and earlier sections work pushed (ExpandedGroups 54f29c9).

2026-10-28 (v3.20.1): list keeps its scroll position and keyboard cursor row after every change (user: "position resets to the top of the list"). refresh_tree saves the scroll value and cursor row key (kind, id, parent), restores the cursor after the rebuild, then the scroll in an idle callback. Rename carries the cursor row. Tested off-screen (harness ~/.var/app/org.inkscape.Inkscape/cache/egscroll): old version jumped to the top and lost the cursor, new one keeps both. Backup ~/.claude/backups/ExpandedGroups-20261028-keepscroll. Uncommitted.

2026-10-28 (v3.21.0): right-click "Reverse Order" (whole Stitch Order row) / "Reverse Order of N" on selected Stitch Order rows (objects and/or sections; a section means all its members). Reverses the selected objects among the numbers they hold; everything else keeps its number. Each object keeps its own section (user 2026-10-28); sections are then gathered back into blocks (grouped()), so a section moves as a block when one of its objects lands far away. Runs through set_stitch_order (hidden Reorder, one undo). Tested with the real stitch_order.py (harness so-sections-test/rev.py): document agrees after every step. Uncommitted, with v3.20.1. Backup expanded_groups_panel.py.before-reverse in ~/.claude/backups/ExpandedGroups-20261028-keepscroll.
2026-10-28: v3.21.0 committed a086164 and pushed (scroll/cursor fix + Reverse Order).

2026-12-01 v3.22.0: Groups/Stitch Order panel now highlights rows for the canvas selection automatically when the panel window (or the Tool Panel host window, if the list is showing) gets focus; runs selection_report via D-Bus (Inkscape has no selection signal). Skips when canvas is empty or equals what the panel itself last selected (select_live records sent_ids; report now also writes top-level "selected" ids). Tested off-screen with faked D-Bus (5 cases). Not tested in live Inkscape (focus behavior). Committed and pushed dbd43bc. Backup ~/.claude/backups/expandedgroups-autohighlight-20261201/.

- Also copied into `/media/william/8TB-DRIVE/Projects-claude/inkscape-virtual-groups/CLAUDE.md` (2026-12-06) so other PCs get it. Update both when anything changes.

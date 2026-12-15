# Known Limitations And Field Notes

Limits of this server that showed up while driving a two-week ABAP build through it
(program upload and activation, maintenance views and their data, SE09 release checks, STMS
import queues, AL11 file checks) on an SAP CAL sandbox, together with the workaround that was
used and the fix that is planned.

How to read the source column:

- **field** - happened during the build (through the same SAP GUI Scripting COM API this server uses)
- **code** - confirmed by reading the `0.2.0` sources, not exercised through the server itself

The build attached with `sap_connect_existing` for reads and single actions and ran its
multi-step flows in own COM scripts, so most items below are gaps that made the server get
bypassed, not defects hit inside it.

**Status in 0.3.0:** L3 (hints), L6, L8, L10, L11 and L12 are fixed - see the *Fixed in 0.3.0*
lines. The limitation text keeps the 0.2.0 behaviour for reference; the other items are still
open.

## Summary

| ID | Area | Limitation in 0.2.0 | Workaround used | Source | Fix |
|---|---|---|---|---|---|
| L1 | Logon | `sap_connect` returns before the logon has completed | Poll for the session and the user name | field / code | Wait for logon, report logon errors |
| L2 | Credentials | One credential set per server (`.env`) | Log on by hand, attach | field | Credentials per logon entry, elicitation fallback |
| L3 | Attach | Index-only selection, empty connections still count, no scripting-disabled hint | Attach by index after opening a new connection | field / code | **Fixed in 0.3.0:** errors name the cause and list the sessions that can be attached. Selection by system name and skipping empty connections remain open |
| L4 | Native dialogs | File dialogs and SAP GUI Security prompts hang or fail calls | Win32 helper pressing the dialog button | field | Dialog detection, call timeout, clear error |
| L5 | ABAP editor | No tool loads a source file into SE38 | Menu route plus native-dialog helper | field | `sap_abap_upload_source` |
| L6 | Window state | Minimized window: toolbar buttons unreachable, tooltips empty | Maximize the window through Win32 | field | **Fixed in 0.3.0:** `sap_window` plus a hint in the error |
| L7 | Large reads | Table, list and source reads land in the tool result | Scripts writing files | field | `save_to` option, compact output |
| L8 | Grid reads | Unreadable cells become `null`; no paging for grids that answer visible rows only | Narrow the selection, read per page | field / code | **Fixed in 0.3.0:** unreadable cells and truncation are flagged, `start_row` scrolls grids that support it |
| L9 | Discovery | Starts at `wnd[0]/usr`, no name filter, labels share the field name | Address grids by known ID | field / code | Probe `wnd[0]`, name filter, label-to-field helper |
| L10 | Popups | Writes behind an open dialog are swallowed; cancel has one fallback | Read the popup before every write | field / code | **Fixed in 0.3.0:** `blocked_by_popup`, wider cancel fallback |
| L11 | Destructive keys | `Shift+F2` deletes an object on SE38 / SE11 initial screens | Cancel the dialog with `F12` | field | **Fixed in 0.3.0:** `sap_send_key` refuses the key there unless `confirm=true` |
| L12 | Waiting | No wait primitive; reads after a key can hit "session is busy" | Poll `Busy` and the status bar | field / code | **Fixed in 0.3.0:** `sap_wait_for` |
| L13 | Flows | One call is one action | Scripts, `sap_set_batch_fields` | field | `sap_run_steps` batch |

## Details

### L1 - `sap_connect` returns before the logon has completed

`OpenConnection` returns before a session exists on the new connection, and the server takes
`Children(0)` at once ("No session available on the connection" if SAP is slower). After Enter
the call returns without waiting for the logon to finish, so the result is a busy error or a
session whose `user` is still empty. In the field the logon needed polling
`connection.Children.Count` for up to about a minute and then `session.Info.User`.

### L2 - One credential set per server

`sap_connect` reads `SAP_USER` / `SAP_PASSWORD` / `SAP_CLIENT` / `SAP_LANGUAGE` from the
environment or the `.env` file - one set for the whole server. With more than one system
(a sandbox next to client systems, each with its own password) `sap_connect` cannot be used for
all of them, and the build's sandbox password lived under a different variable name, so the
server could never log on by itself.

### L3 - Attaching by index

`sap_connect_existing` takes a numeric connection and session index. A connection whose sessions
were all logged off stays in the application's child list with zero sessions and still counts.
The "available" range in the index error prints `0--1` when a connection has no sessions
(cosmetic). When scripting is disabled on that connection the server reports only
"Failed to connect to the requested SAP session".

Field fact behind the last point: `sapgui/user_scripting` is a runtime parameter that applies to
connections opened after it was changed. A connection that was already open stayed
`DisabledByServer` with `Children.Count = 0`; only a newly opened connection was scriptable.

**Fixed in 0.3.0.** The attach error names the connection and the cause: a connection without a
session says so and lists the sessions that can be attached (connection, session, system, client,
user, transaction), a connection with scripting disabled reports that and explains that the
parameter applies to connections opened afterwards, an index outside the range prints the real
range. The agent can still select by index only; empty connections still count.

### L4 - Native Windows dialogs

File Open / Save dialogs (ABAP editor upload, `GUI_DOWNLOAD`) and the SAP GUI Security prompt
("Remember my decision / Allow / Deny", raised on every `GUI_DOWNLOAD`) are native windows of
the `saplogon.exe` process, invisible to the scripting API. While one is open, COM calls hang
or fail with a dispatch error (typically `0x80010002`, "The data necessary to complete this
operation is not yet available"), which the server does not treat as a transient error; calls
have no timeout.

Workaround: a Win32 helper that lists the windows of the `saplogon.exe` process and presses the
wanted button, started before the triggering step; a helper thread that fires the menu and
answers the dialog; long operations run with a time limit, leftover dialogs cancelled before
continuing.

### L5 - No source upload for the ABAP editor

The SE38 front-end editor exposes `LineCount` and `GetLineText` (so `sap_read_textedit` can read
a source) but no text setter, so `sap_set_textedit` cannot load one. The only route is the
Upload menu, which opens a native dialog (L4).

### L6 - Minimized or narrow SAP window

Toolbar buttons of a small or minimized window collapse into a native overflow
(`btnvhmore`) that the scripting engine cannot reach: `sap_get_toolbar_buttons` then lists only
the overflow, a button such as `wnd[0]/tbar[1]/btn[8]` is absent from the element tree, and
tooltips read `None`. Grid and editor reads are unreliable while minimized. The server has no
tool to place the window.

**Fixed in 0.3.0.** `sap_window(action="maximize")` places the window (`restore`, `minimize`,
`activate` and a state-only read exist as well). When a toolbar button, menu or element below
`tbar` / `mbar` is not found, the error carries a `hint` that names the window state as the
likely cause. Tested against a real window; the SAP-specific symptom was not re-run on a live
system.

### L7 - Large reads land in the tool result

`sap_read_table` (capped by `max_table_rows`, 500 by default), `sap_read_textedit` and
`sap_get_screen_elements` return everything as JSON in the tool result. A 2,066-line source
read-back or a transport log would flood an agent's context; the build read such data through
scripts that wrote files.

### L8 - Grid reads

- A cell whose `GetCellValue` raises becomes `null` - unreadable and empty are indistinguishable.
- Some grids answer `GetCellValue` only for their visible rows: the SE38 activation error list
  (first page) and the ATC result list (30 visible rows of 710; that grid has neither
  `FirstVisibleRow` nor a vertical scrollbar and rejects PageDown). The server does not page and
  does not mark the result as truncated.

**Fixed in 0.3.0.** `sap_read_table` returns `truncated` and `next_start_row` on both table types,
and `unreadable_cells` / `unreadable_rows` plus a warning when the grid refused cells. `start_row`
sets `FirstVisibleRow` on grids that scroll, so a grid that answers visible rows only can be read
page by page. A grid without scrollbar and `FirstVisibleRow` (the ATC list above) still cannot be
paged: its rows then come back as unreadable and the warning says so.

### L9 - Discovery scope

`sap_get_screen_elements` starts at `wnd[0]/usr` with depth 2. Grids outside `usr` are missed -
the SE16N result grid (`wnd[0]/shellcont/shell`) and the SE38 error list (a `shellcont`). There
is a type filter but no name or text filter, and a label carries the same `Name` as its field,
which makes "the input field next to this label" a manual match.

### L10 - Popups

- With a modal dialog open, field sets and Save on `wnd[0]` are swallowed without any error; the
  screen stays "not saved". Write tools do not check the topmost window first.
- `sap_handle_popup(action="cancel")` matches a button by text first and falls back to `F12`.
  Some dialogs reject `F12` ("The virtual key is not enabled", COM error 617); there is no
  further fallback to a Cancel button.

**Fixed in 0.3.0.** `sap_set_field`, `sap_press_button`, `sap_select_menu`, the checkbox, radio
button, combobox and tab selectors, `sap_set_batch_fields` and `sap_set_textedit` read the topmost
window first and return `status: blocked_by_popup` with the popup summary; nothing is sent to
`wnd[0]`. Writes that address the popup itself pass. The cancel fallback tries `F12`, `F3`,
`Shift+F3` in that order, sends the next key only while the popup is still open, and returns an
error with `keys_tried` when none closes it (also when the popup state cannot be read after a
key). `sap_wait_for(popup=true)` and `no_popup=true` cover the waiting side.

### L11 - `Shift+F2` deletes objects

On the SE38 and SE11 initial screens `Shift+F2` is *Delete program / object*. The key is a
normal `sap_send_key` value; only Save asks for confirmation.

**Fixed in 0.3.0.** `sap_send_key` reads the transaction and the object name field before it
sends `Shift+F2`. On an SE38 / SE11 initial screen with an object name entered it refuses the key
with an explanation and the hint to send it again with `confirm=true`; when the screen cannot be
read it refuses as well. Other screens are not affected.

### L12 - No wait primitive

`send_vkey` returns at once. If SAP is still processing, the next call fails with "SAP session
is busy processing a previous request"; otherwise it may read the previous screen. Field rule:
a step is complete when `Busy` has cleared **and** the status-bar text has changed from the
value captured before the step - a success text can be the previous step's.

**Fixed in 0.3.0.** `sap_wait_for` waits until the session is no longer busy (`busy_timeout`,
then an error) and, when asked, until the screen changed (`screen_change`: transaction, program,
screen number, active window or title), the status-bar message changed (`status_change`) or a
popup appeared or closed (`popup`, `no_popup`). It returns `timed_out` with the current screen
and popup state. It compares with its own first read, which can already show the new screen
when SAP finished quickly; pass the screen read before the action as `previous_screen` (the
`screen` object that `sap_send_key` and `sap_execute_transaction` return, or the result of
`sap_get_screen_info`) to measure the change from before the action. `timed_out_reason` tells a
condition that was not met (`condition_not_met`) from SAP becoming busy again
(`sap_still_busy`).

### L13 - One call is one action

Flows with waits, popups and assertions (create - upload - save - activate; release task -
request - export; add to import queue - set client - import) cost one round trip per step, and
each call returns screen info. The build ran them as scripts.

## Scripting facts that shape tool results

These are SAP GUI Scripting behaviour, not server defects; they explain many "the tool did
nothing" reports.

- **Unknown dialog: never Enter.** Cancel with `F12`. Modal dialogs are children of the session
  (`GuiModalWindow`), not of the window.
- **Decision texts** sit in fields such as `usr/txtSPOP-TEXTLINE1`; **information dialogs** in
  `usr/txtMESSTXT1`. Some generic dialogs keep their text in an HTML control that cannot be read
  at all - read the selected row or the title instead, then decide.
- **SE38 initial screen:** Enter opens the program attributes; execution is the Execute button
  (`btn[8]` / `F8`). Display of a source without a lock: subobject "Source Code", then `F7`.
- **Grids:** rows by `RowCount`, cells by column *name*; a column's position needs a numeric
  column index. A double-click on a cell opens the detail screen - navigate fresh afterwards.
- **Table controls:** only visible cells carry text.
- **ALV toolbars:** icon-only buttons have empty text - match on the tooltip. The real member
  list of a grid comes from its type information (`GetToolbarButtonId`, `PressToolbarButton`,
  `SelectContextMenuItem`).
- **Context menus of grids** are not reachable through the scripting engine; use the toolbar
  equivalent.
- **A window that is minimized** answers with empty tooltips and unreliable reads (L6).
- **`GUI_DOWNLOAD`** raises the SAP GUI Security prompt on every call until the user answers
  "Remember my decision" at the console (L4).
- **SE16N shows times in UTC**, the ABAP editor in local time - compare like with like.

## What worked well

- Attaching to a logged-on session (`sap_connect_existing`) and the field, menu and popup model
  behind it.
- Popup classification with a safe `auto` action, and `sap_set_batch_fields(validate=True)`
  returning post-Enter feedback.
- Reading the ALV toolbar from the control's type information - the same route the build had to
  find by hand.
- Screenshots through SAP GUI's own `HardCopy`: the SAP window only, never the user's desktop.

## Changes, in order of value for effort

Done in 0.3.0:

1. Attach and connection errors with explicit hints (L3, partly - selection by system name and
   skipping empty connections are open).
2. Write tools report `blocked_by_popup` with the popup summary; wider cancel fallback (L10).
3. `sap_wait_for` for busy, screen change, status change, popup (L12).
4. `sap_window` to maximize, restore, minimize, activate (L6).
5. Grid reads flag unreadable rows and truncation, page where the grid supports it (L8).
6. `Shift+F2` guard on object initial screens (L11).

Open:

7. Native dialog listing with an optional button press, call timeout, `0x80010002` mapping (L4).
8. `save_to` for large reads (L7); discovery from `wnd[0]` with a name filter (L9).
9. Wait for logon in `sap_connect` (L1); credentials per logon entry (L2).
10. `sap_run_steps` batch (L13); `sap_abap_upload_source` (L5).

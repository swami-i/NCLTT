# NCLTT - National Company Law Tribunal Tracker

(Formerly NCLAT Item Watcher.)

## ⬇ Download the app

**[Download NCLTT.zip](https://github.com/swami-i/NCLTT/releases/latest/download/NCLTT.zip)** (Windows), then unzip it and double-click `NCLTT.exe`.
`How to use.txt` in the zip explains the rest.

Don't use the green **Code → Download ZIP** button or **Source code (zip)**: those hold only the code, not the app.

Watches the NCLAT live display board (nclat.nic.in), and the NCLT bench boards
(nclt.gov.in/dBWeb) for benches in use, every 30 seconds and alerts you when a
court reaches the item number you choose.

## Dev and real builds
The build's file name decides its identity. A name containing `-dev` (and any run
from source) is **NCLTT-dev**: own data folder (`%LOCALAPPDATA%\NCLTT-dev`, or
`./data` from source), default port 8775, notification identity `NCLTT.Dev` and
Installed-apps entry, so it runs beside the real **NCLTT** (port 8765,
`NCLTT.Tracker`). On its first run the real NCLTT copies `%LOCALAPPDATA%\NCLAT
Item Watcher` across and removes the old Installed-apps entry and Start menu shortcut.

## Sharing it
Send people **`NCLTT.zip`**. It holds the single
`NCLTT.exe` (no Python or install needed, Windows 10/11) and a
plain-English `How to use.txt`.

## Files
| File | What it is |
|---|---|
| `dist/NCLTT-dev.exe` | The dev build of the app. Everything is inside this one file. |
| `dist/How to use.txt` | Guide for users. |
| `ncltt.py` | Source: checks the board, raises alerts, serves the window. |
| `ui.html` | Source: the app's screen. |
| `NCLTT.pyw` | Runs from source with Python (for you, while editing). |
| `build_exe.bat` | Rebuilds the .exe after a code change (needs Python on the build PC only). `set NAME=` picks the build: `NCLTT-dev` or `NCLTT`. |
| `make_shortcut.ps1` | Run by the app at start-up: makes a Start menu shortcut that gives its notifications their own name and logo. |
| `app.ico`, `court_tracker.png`, `version_info.txt` | App icon, notification logo and file details baked into the .exe. |

## How position is worked out
Two sources: the live board (every 30s) for what's being heard now, and each
court's consolidated list (`details/<court>`, every 3 min, and immediately after
an unexpected jump) for Completed / Pass Over / Yet to be Taken. The app keeps a
"court is up to" position: small forward steps on the board move it at once;
jumps of more than 5 items or steps backward are logged as out-of-turn/recalled
and only count once the court list confirms them. Alerts use that position; the
"your item is up" alert also fires the moment the board shows your item. Every
move is kept in a per-court timeline (`timeline.json`, reset daily).

## Cause lists, case numbers and NCLT
- **Cause lists** (PDF, read with `pypdf`) map case numbers to items. NCLAT: the
  day's PDFs on nclat.nic.in/cause-list, matched to courts by their header;
  supplementary lists are kept apart (the board shows them as `01S`). NCLT: each
  bench's `/<bench>/cause-list?field_cause_date_value=<date>` page, PDFs read in
  layout mode. Parsed results are cached per PDF in `causelists/<date>/`, refreshed
  every 30 min, in background threads.
- **NCLT order.** NCLT numbers items in series (1, 101, 201...) and doesn't always
  print them in numeric order, so an NCLT court's position is the matter's place
  in its cause list; the board's item is the label. A list is only used if it
  looks sane (`list_ok`: no duplicate serials, at most 2 backward steps) and the
  board's case matches the list's entry for the item being heard; otherwise that
  court follows the board's numbers. Today about 7 of 18 courts sampled passed.
- **Not reached.** When the court has been idle 30 min past `court_ends_at` + 30
  min (or the day rolls over) and your item was never called and is still pending
  or passed over, the app toasts, then looks up the case (NCLAT `display-board/
  cases_details` + `view_details`; NCLT `efiling.nclt.gov.in caseHistoryoptional.drt`;
  neither has a CAPTCHA) hourly then every 6 h, up to 12 tries, until a hearing
  date after the missed day or "disposed" appears.
- Tests: `python tests\test_causelists.py`, `python tests\test_nclt_tracking.py`
  (fixtures from 17.12.2026 in `tests/fixtures`).

## Time estimates
Pace = sitting minutes since `court_starts_at` (default 10:30, minus `lunch_break`,
default 13:00-14:00; editable in the app under Court timings) / matters done per the court list; after 20+ minutes of
watching it switches to the observed pace over the last 90 minutes. ETA =
pending matters between the court's position and the target × pace (+ half a
matter if the court is sitting), laid onto the clock skipping lunch. Both
times are editable in settings.json.

## Built to keep working without updates
- **Two data sources.** Reads the board's JSON feed. If that fails or changes
  shape, it falls back to reading the public display-board page itself.
- **Editable addresses.** If NCLAT moves the board, change the URLs in
  `%LOCALAPPDATA%\NCLTT\settings.json` on each PC and restart the app.
  No rebuild needed. That file also sets the check interval (default 30s, min 15s) and port.
- **Few dependencies.** The Python standard library plus `pypdf` (cause lists) and
  `pystray`/`pillow` (tray), all bundled in the exe; the Edge browser built into
  Windows for its window, and Windows' own notifications. The cause-list, NCLT and
  case-status addresses are fixed in the code (not in settings.json).
- **Self-healing.** Retries on the next check after a network error, never alerts on a
  failed check, picks another port if 8765 is taken, and keeps reminders in
  AppData so they survive restarts and replacing the .exe with a new version.
- A court that starts a second list later in the day (back at item 1) is handled.

## Updates
Every hour the app asks GitHub for the latest release. When there's a newer one it
shows a pop-up once and a banner in the window with the release notes ("What's new").
**Update now** (or tray > Update to …) downloads `NCLTT.zip`, checks it against
`NCLTT.zip.sha256`, swaps in the new .exe and restarts; reminders are kept. Nothing
installs without that click. Dev builds and source runs don't update themselves.

To release: add the version's section to [CHANGELOG.md](CHANGELOG.md), bump `VERSION`
in `ncltt.py` and `version_info*.txt`, then push a `vX.Y` tag. The Build workflow
tests, builds and publishes the release with those notes.

What it can't survive: NCLAT removing the live board entirely, or changing
both the feed and the page layout at once. Then the parsing in
`ncltt.py` needs updating and `build_exe.bat` rerun.

## Tray icon
While running, the app shows `court_tracker.png` in the notification area (pystray,
run on a daemon thread). The tooltip shows the status and the next reminders. Left-click
opens the window; the right-click menu has Open, the status lines, Check the board now,
Stop alarm sound (only while an alarm is ringing), Play a test alert, and Quit. The menu
refreshes after every check, alarm and acknowledgement. Running from source needs
`pip install pystray pillow`; if pystray is missing the app runs without the icon.

## Installed apps / uninstall
On each start the exe writes a per-user entry at
`HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall\NCLTT` (or `\NCLTT-dev`)
(no admin needed), so it appears in Settings > Installed apps and Programs and
Features. Its UninstallString runs `"NCLTT.exe" --uninstall` (add
`--quiet` to skip the dialogs). That stops a running copy; deletes the Uninstall,
AppUserModelId and notification-settings registry keys, the Start menu shortcut
and `%LOCALAPPDATA%\NCLTT`; then deletes the .exe a few seconds
after exiting (and its folder only if it's empty).

## Data and logs
Each user's reminders, settings and `log.txt` are in
`%LOCALAPPDATA%\NCLTT`. When run from source, they're in `data/` instead.

## License
Free and open source under the [MIT License](LICENSE): use, copy, change and share it. It comes with no warranty; always confirm the status in court.

## Privacy
Full privacy policy: https://swami-i.github.io/NCLTT/privacy.html

NCLTT runs only on your computer. It contacts only the official tribunal
websites it needs: nclat.nic.in (display board, court lists, cause lists, case
status), nclt.gov.in (NCLT display boards and cause lists) and
efiling.nclt.gov.in (NCLT case status). The only things it sends them are the
bench, case number or item you are looking up. Once an hour it also asks
api.github.com whether a newer release exists (nothing about you is sent). Your reminders, settings and
log stay on your computer (`%LOCALAPPDATA%\NCLTT`). There is no account,
analytics or telemetry.

This program will not transfer any information to other networked systems
unless specifically requested by the user or the person installing or
operating it.

## Code signing policy
Free code signing provided by [SignPath.io](https://about.signpath.io), certificate by [SignPath Foundation](https://signpath.org).
*(Applied for; releases are unsigned until the application is approved.)*

- Committers and reviewers: [swami-i](https://github.com/swami-i)
- Approvers: [swami-i](https://github.com/swami-i)
- Privacy policy: https://swami-i.github.io/NCLTT/privacy.html

Every release is built from this repository's source by the
[Build workflow](.github/workflows/build.yml) on GitHub Actions; only those
builds are signed, and each signing request is approved by hand.

### What NCLTT changes on your system
On first run it adds a Start menu shortcut (needed for Windows notifications),
an entry in Settings > Apps > Installed apps, and a data folder in
`%LOCALAPPDATA%\NCLTT`. Uninstalling it from Installed apps removes all three
(see [How to use](dist/How%20to%20use.txt), "Removing the app").

# FileOrganizer

A quiet Windows tray utility built with PyQt6. It watches folders such as
Downloads, waits for new files to settle, and moves them into the destinations
you configure. There is no main window and no console: the app lives in the
system tray and reports through tray notifications and a local log.

---

## Features

- Watch multiple folders and route each file category to its own destination
- Optional exact file-type folders (for example `PDF/`, `DOCX/`, `ZIP/`)
- Optional custom extension rules (for example direct `.psd` files to Images)
- Optional chronological sub-folders such as `2026/12-December`, with an
  `Unknown date` fallback when Windows cannot represent a file's timestamp
- Duplicate policies: rename the new file, skip it, or overwrite with a
  recoverable backup
- Skips OneDrive and other cloud-only placeholders by default, so reading a
  file does not trigger a download
- A first-scan preview for every newly watched folder, with **Organize Existing
  Files** and **Only Organize New Files** choices
- Undo that restores the file, verifies that it has not changed, and excludes
  restored files from being organized again until their contents change
- Safe moves that never silently overwrite a destination and never leave a
  duplicate behind when a source cannot be deleted
- Destination and watch-folder validation: drive roots, Windows, Program Files,
  ProgramData, the app's own data folder, user-profile roots, device paths, and
  admin shares are rejected
- Bounded retries with backoff (5 s, 15 s, 60 s, 5 min, 15 min; eight attempts)
  plus failed/waiting counts in the tray
- Unavailable watch folders and rejected destinations shown in the tray status
- A single-instance guard and a named mutex used by the installer
- Optional launch at Windows login, written only when the setting changes
- Optional FreelanceDashboard link that logs only files matched to a project
- Rotating local log, move history, and settings stored in
  `%APPDATA%\FileOrganizer`; overwrite backups live under
  `%LOCALAPPDATA%\FileOrganizer\backups`
- Tray action to open the backups folder, plus Move History actions to open it
  or clean up old orphaned backups
- Packaged Windows build with PyInstaller, plus an optional Inno Setup
  installer

---

## Quick Start

### 1. Install dependencies

Python 3.11 or newer is required. The current build is tested with Python
3.14.6 and PyQt6 6.11.0.

```powershell
python -m pip install -r requirements.txt
```

### 2. Run the app

```powershell
python src/main.py
```

To run without a console window, use `pythonw`:

```powershell
pythonw src/main.py
```

On first run, the app opens Settings. Add at least one watch folder and set the
destinations you want. Saving starts the watcher immediately.

Existing project-root `config.json`, `history.db`, and `fileorganizer.log`
files are copied into `%APPDATA%\FileOrganizer` once. This migration is
marked as complete so deleting the AppData copy later does not silently restore
an old repository copy.

**Upgrading from the pre-rename build:** the first launch copies
`config.json`, `history.db`, the rotating log, and crash logs from
`%APPDATA%\FileOrganizerStealth` into the new folder. The old folder is left
untouched. Overwrite backups are not copied because they can be large and
existing history rows already point at their original absolute paths; undo
continues to read them in place. The old product name appears only in these
one-time migration paths and in the installer's upgrade mutex and cleanup of
the old startup entry; all new data, assets, build output, and registry entries
use `FileOrganizer`.

### Project layout

The application is a package under `src/fileorganizer`; `src/main.py` is a thin
development and PyInstaller entry point. The package is split into:

- `main.py`: single-instance guards, exception hooks, and Qt startup
- `app.py`: tray lifecycle and the background watcher thread
- `ui.py`: settings, preview, and scan dialogs
- `ai_sorter.py`, `safe_move.py`, `config_store.py`, `history.py`, and the
  supporting safety modules

Tests import the package directly instead of relying on flat modules. Run them
from the repository root with `python -m pytest -q`.

---

## First Scan of a New Folder

When you add a watch folder that has not been seen before, the app runs a
dry-run preview before moving anything. It lists the files that would be
organized:

- **Only Organize New Files** leaves the files already in the folder untouched.
  Each existing file is recorded in a persistent exclusion list. A file becomes
  eligible again only if its size or modified time changes, or if you choose
  **Re-enable All Skipped** in Move History.
- **Organize Existing Files** lets the watcher organize the folder normally.

The preview does not create folders or move files. If several new watch
folders share a destination, the list accounts for duplicate names in scan
order. The choice also covers files that are temporarily skipped, even if
no files are ready to move yet.

If a new folder is offline or cannot be read in full, it stays out of the
watcher. Other folders that have completed their preview can still run.
Choose **Scan Now** after reconnecting the folder to retry its preview.
Closing the preview leaves the choice pending.

The first scan also requires files to settle. A file must be at least
`min_file_age_seconds` old (10 seconds by default) and must have the same size
and modified time on two consecutive scans (5 seconds apart). This prevents
moving a file while a browser or cloud client is still writing it.

---

## Build the Windows App

Development runs use `python src/main.py`; the packaged build does not require
Python on the target machine.

```powershell
python -m pip install -r requirements-dev.txt
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

The build runs the test suite, Ruff, and mypy first. Use `-SkipChecks` only
when you intentionally want to package without those checks.

The executable is written to:

```text
dist\FileOrganizer\FileOrganizer.exe
```

Run that copy, not the intermediate `build\FileOrganizer\FileOrganizer.exe`.
The `build` folder is PyInstaller scratch space and lacks the bundled
`_internal` runtime, so launching it fails with a missing `python314.dll`
error.

To compile the installer, install [Inno Setup 6](https://jrsoftware.org/isinfo.php)
and run:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -Installer
```

The installer is written to `dist\installer\FileOrganizer-Setup.exe`. It
installs per user under `%LOCALAPPDATA%\Programs\FileOrganizer`, uses the
same named mutex as the running app, and removes the launch-at-login registry
value during uninstall. Your settings and move history are kept.

The new installer uses a new `AppId` and install folder, so Windows treats it
as a separate product from the pre-rename build. The old executable stays in
its original folder until you uninstall that build; the new installer does not
delete another product's files. The first launch migrates settings, history,
and the old launch-at-login entry automatically. Once you have confirmed the
new version, uninstall the pre-rename build to remove its leftover program
files.

The build uses `assets\FileOrganizer.ico`. Regenerate the tray and icon
assets from the master PNG with:

```powershell
python packaging\generate_icons.py
```

The build is unsigned by default. To sign the executable and installer with a
certificate already installed in your user certificate store, pass its
thumbprint:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 `
  -Installer -CertificateThumbprint <certificate-sha1-thumbprint>
```

The script uses `signtool.exe` from the Windows SDK and timestamps the
signature. Without a certificate, unsigned tray apps can trigger SmartScreen or
antivirus prompts, so sign before distributing broadly. The product is
described as a quiet background organizer rather than a hidden tool.

---

## Running Tests

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m ruff check src tests
python -m mypy
```

The suite covers safe moves, sorting rules, duplicate handling, undo and
exclusions, config migration, path validation, retry limits, settlement,
dashboard matching, and offscreen GUI/tray smoke tests. The GUI tests use Qt's
`offscreen` platform, so they do not need a visible desktop.

---

## Configuration

Settings normally live in `%APPDATA%\FileOrganizer\config.json` and are
managed by the Settings dialog. A generic template is committed as
`config.example.json`; the real config is intentionally ignored by git.

```json
{
    "config_version": 6,
    "watch_folders": [
        "C:\\Users\\Example\\Downloads"
    ],
    "use_chronological": true,
    "routing_map": {
        "Images": "C:\\Users\\Example\\Pictures",
        "Documents": "C:\\Users\\Example\\Documents",
        "Spreadsheets": "C:\\Users\\Example\\Documents",
        "Presentations": "C:\\Users\\Example\\Documents",
        "Code": "C:\\Users\\Example\\Documents\\Projects",
        "Archives": "C:\\Users\\Example\\Documents",
        "Videos": "C:\\Users\\Example\\Videos",
        "Audio": "C:\\Users\\Example\\Music"
    },
    "extension_map": {
        ".psd": "Images",
        ".json": "Documents"
    },
    "sort_by_extension": false,
    "dashboard_db_path": "",
    "duplicate_policy": "rename",
    "ignore_patterns": [
        "desktop.ini",
        "Thumbs.db",
        "~$*",
        ".DS_Store"
    ],
    "ignore_hidden": true,
    "skip_cloud_only": true,
    "min_file_age_seconds": 10,
    "previewed_watch_folders": [],
    "paused": false
}
```

Notes:

- Paths are expanded (`~`, `%VAR%`) and stored as normalized absolute paths.
- If a category is absent from `routing_map` or left blank in the UI, files of
  that category are sorted locally inside the watched folder.
- `extension_map` adds or overrides file types. Keys are extensions (with or
  without a leading dot) and values must be one of the categories in the
  built-in table. The Settings dialog provides a **Custom File Types** editor
  using one `extension = Category` rule per line.
- `sort_by_extension` adds an exact file-type folder (for example `PDF`) to the
  selected destination, or creates it locally if no destination is set.
- `use_chronological` adds `Year/MonthName` folders, for example
  `2026/12-December`. The date comes from the file's modified time. If Windows
  cannot represent that timestamp (for example a date before 1970), the file
  goes into an `Unknown date` folder instead of being retried forever.
- `duplicate_policy` is `rename` (keep both), `skip` (leave the destination
  alone), or `overwrite` (move the old destination to a backup, then place the
  new file). Overwrite backups are stored under
  `%LOCALAPPDATA%\FileOrganizer\backups`, recorded in history, and kept while
  their history row remains so undo can use them. When old history rows are
  pruned, their backups are removed only after verification. If a backup was
  modified, both the backup and its history row stay visible for manual review.
  Backups left behind by an interrupted move are removed after the creation
  time recorded in their history row is thirty days old. Backups that have no
  history row at all are removed only after the app has observed them as
  unreferenced for thirty days. These clocks live in the history database, so
  file creation and modified times are never used.
- `ignore_patterns` are case-insensitive glob patterns matched against file
  names. `ignore_hidden` also skips Windows hidden/system files, dotfiles, and
  symlinks.
- `skip_cloud_only` leaves OneDrive and other cloud placeholders untouched so
  the app does not trigger a download. It also prevents an overwrite from
  backing up a cloud-only destination. Turn it off only if you want the app to
  hydrate those files; the same warning is shown in Settings.
- `min_file_age_seconds` defers young files. The settings UI limits it to
  0–300 seconds. Zero disables the settle wait and stability check.
- `previewed_watch_folders` is maintained by the first-scan preview. Removing a
  folder from `watch_folders` and adding it again keeps its preview decision.
  Closing the preview with X or Escape cancels the decision and leaves the
  folder un-previewed, so it is shown again later.
- `paused` preserves the tray's Pause/Resume state across restarts and settings
  changes.
- Older config files are migrated on load. The legacy single-folder
  `target_folder` key is still accepted, and a UTF-8 BOM is tolerated.
- A corrupt config is backed up as `config.json.bak` before defaults are
  returned; the tray shows a warning. If a backup already exists, a second
  unreadable file is kept as `config.json.corrupt-*.bak` instead of replacing
  the first one.

### Allowed locations

Watch folders and destinations cannot be:

- A drive root such as `C:\`
- Inside Windows, Program Files, ProgramData, or the app's AppData folder
- The shared `Users` folder or the current user-profile root
- A device path such as `\\?\C:\Windows` or an administrative share such as
  `\\server\C$`

A watch folder must exist, cannot be the same as or inside a destination, and
cannot overlap another watch folder. Routes that fail validation after the app
starts are skipped and reported in the tray instead of being used.

---

## Supported File Types

| Category | Extensions |
| --- | --- |
| Images | `.jpg`, `.jpeg`, `.png`, `.gif`, `.bmp`, `.webp`, `.svg`, `.heic`, `.tif`, `.tiff` |
| Documents | `.pdf`, `.doc`, `.docx`, `.txt`, `.rtf`, `.odt`, `.md`, `.epub` |
| Spreadsheets | `.xls`, `.xlsx`, `.csv`, `.ods` |
| Presentations | `.ppt`, `.pptx`, `.odp` |
| Code | `.py`, `.js`, `.ts`, `.html`, `.css`, `.cpp`, `.c`, `.h`, `.cs`, `.java`, `.json`, `.xml`, `.yaml`, `.yml`, `.sql`, `.ipynb` |
| Archives | `.zip`, `.rar`, `.7z`, `.tar`, `.gz`, `.iso` |
| Videos | `.mp4`, `.mkv`, `.avi`, `.mov`, `.wmv`, `.flv`, `.webm`, `.m4v` |
| Audio | `.mp3`, `.wav`, `.aac`, `.flac`, `.ogg`, `.m4a`, `.opus` |
| Executables | `.exe`, `.msi`, `.apk`, `.bat` |
| Fonts | `.ttf`, `.otf` |

Unknown extensions go to **Others**. Files with no extension at all are not
organized because they are often system or configuration files; this is
deliberate.

Add or replace entries in Settings under **Custom File Types**. For example,
`.psd = Images` routes Photoshop files with the image category. Invalid
categories are rejected before the dialog saves, and the built-in table remains
available for every extension you do not override.

### Incomplete downloads

Files ending in `.!qb`, `.!ut`, `.aria2`, `.bc!`, `.crdownload`, `.download`,
`.fdmdownload`, `.opdownload`, `.part`, `.partial`, or `.tmp` are ignored. If a
file has a sibling with one of those suffixes, it is skipped until the download
finishes. Other files must pass the settle check described above. A BitTorrent
client that preallocates the full size under the final filename cannot be
detected from size and time alone; the temporary suffix is the reliable signal.

### Duplicate names and compound extensions

Under the default `rename` policy, `report.pdf` becomes `report (1).pdf`.
Compound suffixes stay intact: `archive.tar.gz` becomes
`archive (1).tar.gz`, not `archive.tar (1).gz`. If adding the counter would
exceed Windows's 255-character limit for a single filename, the stem is
shortened first so the final name still fits.

---

## Retries and Status

A failed move is retried after 5 seconds, then 15 seconds, 60 seconds,
5 minutes, and 15 minutes. After eight attempts the file is marked failed and
is no longer retried automatically. The tray tooltip shows waiting and failed
counts, the newest error, unavailable watch folders, and ignored destinations.

**Scan Now** wakes the watcher immediately, clears retry cooldowns, and gives
failed files a fresh set of attempts.

If the move history database cannot be written, sorting pauses instead of
making moves that cannot be undone. The tray shows a warning and Scan Now
retries after the database problem is fixed.

---

## Move History and Undo

Move History shows the latest moves first, 200 at a time; **Show Older** loads
more. The newest 1,000 moves are normally retained, plus any older rows kept
because their overwrite backup was modified or a dashboard insert is still
queued. Times are shown in the local time zone. **Open Backups Folder** shows
the files kept by overwrite moves, and **Clean Up Old Backups** applies the same
safe orphan-retention rules.

Undo verifies the destination's size and modified time before restoring the
file. Overwrite backups are also checked against a full-file SHA-256 recorded
before the move, so an edit in the middle of a file with the same size and time
is still detected. If the destination is missing (for example an offline drive)
or has changed, the move is marked **Missing** or **Changed** and can be
retried later. For a changed file, the dialog also offers **Restore Anyway**
after a confirmation.

After a restore, the original path is added to a persistent exclusion list so
the watcher does not immediately move the same file again. If you replace or
edit the restored file, its signature changes and it becomes sortable again.
Use **Allow Re-sorting** for one selected file or **Re-enable All Skipped** to
clear all exclusions.

---

## FreelanceDashboard Integration (Optional)

Set **FreelanceDashboard Database** in Settings to an existing `freelance.db`
file used by
[FreelanceDashboard](https://github.com/XcharizardY/FreelanceDashboard). The
organizer never creates a database for a mistyped path and does not change the
dashboard's SQLite journal mode.

For each moved file, the organizer:

1. Matches whole tokens in the filename against active projects and clients
   (underscores and other separators count as boundaries).
2. Prefers a project-name match. A client match is used only when it identifies
   exactly one project; ambiguous files are left unassigned.
3. Types the file as `INVOICE`, `CONTRACT`, `ASSET`, or `GENERAL` using whole
   filename tokens.
4. Logs it to `project_documents` **only when a project was matched**.

Insert failures are queued in the move history. A temporary failure (database
locked, offline, or on a disconnected drive) stays queued across restarts and
is retried every 30 seconds for up to thirty days. After that, or immediately
for a permanent constraint error such as a project that no longer exists, the
dashboard entry is dropped, a tray warning is shown, and the loss stays visible
in Move History. The moved files themselves are unaffected.

Unmatched personal files are not written to the shared database. The dashboard
link is metadata only; it does not change where files physically land. Undo
updates the matching dashboard row to `RESTORED` and points it at the restored
path. Leave the field blank to run fully standalone.

Because the dashboard owns its SQLite file, keep `freelance.db` outside
cloud-synced folders when possible. Two applications writing a live database
inside OneDrive can create sync conflicts even though the organizer leaves the
journal mode alone.

The same applies to destinations: if a route points inside OneDrive, Dropbox,
or another sync folder, that service will upload every organized file. Choose
local destinations when that is not wanted. The organizer does not inspect or
change your sync client.

---

## Logging and Privacy

The rotating log is at
`%APPDATA%\FileOrganizer\fileorganizer.log`. It rotates at 2 MB and
keeps three backups. It records lifecycle events, moved-file source and
destination paths, the first time each file is skipped and why (repeat skips
are only written at debug level), and errors. Because full paths are recorded,
review the log before sharing it.

Overwrite backups are stored under
`%LOCALAPPDATA%\FileOrganizer\backups`. Backups created by older versions
under `%LOCALAPPDATA%\FileOrganizerStealth\backups` or
`%APPDATA%\FileOrganizerStealth\backups` remain readable, so undo still
works after upgrading. Open the current folder from the tray (**Open Backups
Folder**) or from Move History, where **Clean Up Old Backups** removes abandoned
files after thirty days. For a backup recorded in history, that clock is the
creation time stored with its move row; for a file with no history row, it is
the first time the app observed the file as unreferenced. Windows file creation
and modification times are never trusted, because copying or renaming can
preserve a misleading old timestamp. Orphan cleanup never removes a file that a
normal (non-interrupted) move still references for undo, and a modified backup
is retained with its history row for manual review.

Move history is stored separately at
`%APPDATA%\FileOrganizer\history.db` so undo works without the dashboard.
Uninstalling the app does not delete either file.

Open the log from the tray menu (**Open Logs**) or from Settings.

---

## Tray Controls

- **Status** shows watched folder count, waiting/failed files, unavailable
  folders, and rejected destinations
- **Pause / Resume Watching** stops or restarts moving files without quitting
- **Scan Now** wakes the watcher and clears retry cooldowns
- **Move History** reviews moves, retries undo, opens destinations, and manages
  re-sorting exclusions
- **Settings** edits watch folders, destinations, duplicate policy, settlement,
  ignore rules (including cloud-only files), dashboard link, and startup
  behavior
- **Open Logs** opens the rotating log file
- **Open Backups Folder** opens the overwrite backups store
- **Quit Organizer** stops the watcher and exits

Saving Settings while paused keeps the app paused.

If the folder icon is not visible next to the clock, it may be in the hidden
icons overflow. Select the `^` chevron and drag the FileOrganizer icon onto the
taskbar, or enable it under **Settings > Personalization > Taskbar > Other
system tray icons**. Windows hides newly installed tray icons by default; the
app keeps running either way.

---

## Requirements

- Windows 10 or newer
- Python 3.11+ for development; tested with Python 3.14.6
- PyQt6 6.11.0 for development
- PyInstaller 6.22.3 and Inno Setup 6 only for building the packaged app

Pinned dependencies are in `requirements.txt` and `requirements-dev.txt`.
Everything else the app uses (`sqlite3`, `winreg`, `logging`, `threading`) is in
the Python standard library.

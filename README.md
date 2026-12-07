# FileOrganizerStealth

A silent, background-running desktop utility built with PyQt6 that automatically organizes files across your entire system.

Unlike standard file managers, FileOrganizerStealth runs invisibly in the system tray, watching high-traffic directories (like Downloads) and instantly routing files to custom local or cloud destinations based on their exact file type.

---

## Features

* Watch multiple high-traffic folders simultaneously
* Map specific file categories (Images, Documents, Code) to custom drives or cloud folders
* Dynamically generate exact file-type folders (e.g., `PDF/`, `DOCX/`)
* Smart System Scan to automatically find existing Windows and OneDrive destination folders
* Chronological sub-sorting to organize files by `Year/Month`
* Stealth operation via the Windows system tray with zero desktop clutter
* Built-in collision handling with configurable duplicate policy: rename the new file, skip it, or overwrite the existing one
* Safety rules for ignore patterns, hidden/system files, symlinks, and app-owned files (`config.json`, logs, history)
* Configurable settle window (10 seconds by default) so files are not moved while they are still being written
* Move history with one-click undo from the tray, stored locally in `%APPDATA%\FileOrganizerStealth\history.db`
* Tray controls for pause/resume, Scan Now, move history, settings, and logs
* Single-instance guard so two copies cannot watch and move the same folders
* Portable user data: config, history, and logs live in `%APPDATA%\FileOrganizerStealth`, not the install folder
* Packaged Windows build with PyInstaller and an optional Inno Setup installer
* Skips files that are still actively downloading, even ones that write directly to their final extension instead of a `.part`/`.crdownload` staging name
* Optional launch at Windows login, registered silently via the registry (no console window)
* Rotating log file (`stealth_organizer.log`) with a one-click "View Logs" button, since a tray app has no visible console
* Optional link to a [FreelanceDashboard](../FreelanceDashboard) instance: organized files are matched to active projects/clients by filename and logged to a shared SQLite database for the dashboard to pick up

---

## Quick Start

### 1. Install dependencies

```bash
pip install -r requirements.txt

```

### 2. Run the app

```bash
python src/main.py

```

To run without a console window (recommended for everyday use), launch with `pythonw` instead:

```bash
pythonw src/main.py

```

This is also exactly what happens automatically if you enable **Launch automatically when Windows starts** in Settings.

On first run, any existing project-root `config.json`, `history.db`, and `stealth_organizer.log` are copied into `%APPDATA%\FileOrganizerStealth`. The originals are left in place.

---

## Build the Windows App

Development runs use `python src/main.py`; the packaged build does not require Python on the target machine.

```powershell
pip install -r requirements-dev.txt
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
```

The executable is written to `dist\FileOrganizerStealth\FileOrganizerStealth.exe`.

To compile the installer, install [Inno Setup 6](https://jrsoftware.org/isinfo.php), then run:

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -Installer
```

The installer is written to `dist\installer\FileOrganizerStealth-Setup.exe`. It installs per user under `%LOCALAPPDATA%\Programs\FileOrganizerStealth`. If you enable launch-at-login from Settings, the registry entry points at the packaged executable rather than `main.py`.

The build uses `assets\FileOrganizerStealth.ico` for the executable and installer. Regenerate the tray/ICO assets from the master PNG with:

```powershell
python packaging\generate_icons.py
```

---

## Running Tests

The test suite covers the sorting engine and safety rules, move history/undo, dashboard bridge, config handling, and headless GUI/tray smoke tests:

```bash
pip install -r requirements-dev.txt
python -m pytest
```

---

## Config Format

The app saves your routing preferences in `%APPDATA%\FileOrganizerStealth\config.json`. Settings update automatically when using the UI, but you can also edit this file directly:

```json
{
    "config_version": 2,
    "watch_folders": [
        "C:/Users/saidm/Downloads"
    ],
    "use_chronological": false,
    "routing_map": {
        "Images": "C:\\Users\\saidm\\OneDrive\\Pictures",
        "Documents": "C:\\Users\\saidm\\OneDrive\\Documents",
        "Code": "C:\\Users\\saidm\\OneDrive\\Documents\\VS code",
        "Archives": "C:\\Users\\saidm\\OneDrive\\Documents"
    },
    "sort_by_extension": true,
    "dashboard_db_path": "C:\\Users\\saidm\\OneDrive\\Documents\\VS code\\FreelanceDashboard\\data\\freelance.db",
    "duplicate_policy": "rename",
    "ignore_patterns": ["desktop.ini", "Thumbs.db", "~$*", ".DS_Store"],
    "ignore_hidden": true,
    "min_file_age_seconds": 10
}

```

Notes:

* If a category is left out of `routing_map` (or left blank in the UI), files of that type will be sorted locally inside the watched folder.
* `sort_by_extension` forces the engine to append exact folders (like `\ZIP`) to the end of the routing path.
* `dashboard_db_path` is optional. Leave it blank (or omit it) to run the organizer standalone with no dashboard integration.
* `duplicate_policy` is `rename` (keep both files), `skip` (leave the existing destination untouched), or `overwrite` (replace it).
* `ignore_patterns` are glob patterns applied to file names. `ignore_hidden` also skips Windows hidden/system files, dotfiles, and symlinks.
* `min_file_age_seconds` defers files until they have been unchanged for that many seconds. The settings UI limits it to 0–300.
* Older `config.json` files are migrated on load; `target_folder` is still accepted as a legacy single watched folder.

---

## Supported File Types

The engine automatically recognizes and categorizes:

* **Images**: `.png`, `.jpg`, `.jpeg`, `.gif`, `.bmp`, `.webp`, `.svg`, `.heic`, `.tiff`
* **Documents**: `.pdf`, `.docx`, `.txt`, `.rtf`, `.odt`, `.doc`
* **Spreadsheets**: `.xlsx`, `.csv`, `.xls`, `.ods`
* **Presentations**: `.pptx`, `.ppt`, `.odp`
* **Code**: `.py`, `.js`, `.html`, `.css`, `.cpp`, `.json`, `.yaml`, `.sql`, etc.
* **Archives**: `.zip`, `.rar`, `.7z`, `.tar`, `.gz`
* **Videos**: `.mp4`, `.mkv`, `.avi`, `.mov`, `.wmv`, `.flv`
* **Audio**: `.mp3`, `.wav`, `.aac`, `.flac`, `.ogg`, `.m4a`
* **Executables**: `.exe`, `.msi`, `.apk`, `.bat`
* **Fonts**: `.ttf`, `.otf`

Files still being downloaded are skipped rather than moved mid-write. Anything with a `.crdownload`, `.part`, `.tmp`, or `.download` extension is ignored outright; anything else waits until it has been unchanged for the configured settle window (10 seconds by default) and is retried on the next poll cycle.

---

## FreelanceDashboard Integration (optional)

If you point **FreelanceDashboard Database** (in Settings) at a `freelance.db` file shared with a [FreelanceDashboard](../FreelanceDashboard) JavaFX app, every file the organizer moves is additionally:

1. Matched against that database's active projects/clients by filename (whole-word match, so "App" won't match "Apple")
2. Typed as `INVOICE`, `CONTRACT`, `ASSET`, or `GENERAL` based on filename keywords
3. Logged to a `project_documents` table in the shared SQLite database, in WAL mode so both apps can read/write concurrently without locking each other out

This is purely additive metadata for the dashboard to consume — it does **not** change where files physically land; your `routing_map`, chronological sub-folders, and extension folders all behave exactly as configured regardless of whether a dashboard is linked.

Leave the field blank to run fully standalone.

---

## Logging

All lifecycle events, file moves, skips, and errors are written to `%APPDATA%\FileOrganizerStealth\stealth_organizer.log`, since the tray app has no visible console to print to. The log rotates automatically at 2MB (keeping 3 backups) so it won't grow unbounded.

Move history is kept separately in `%APPDATA%\FileOrganizerStealth\history.db` (latest 1,000 moves) so **Move History → Undo Selected** works even when the dashboard link is disabled.

Open the log directly via **Settings → Startup & Diagnostics → View Logs**, or from the file itself. Uninstalling the app does not delete your config or history.

---

## Usage

* **Open Settings**: Right-click the tray icon and select "Settings"
* **Pause / Resume Watching**: Temporarily stop moving files without quitting the app
* **Scan Now**: Wake the watcher immediately instead of waiting for the next poll
* **Move History**: Review recent moves, undo one, or open its destination folder
* **Open Logs**: Jump straight to the rotating log file
* **Watched Folders**: Add or remove the folders the app monitors
* **File Handling**: Choose the duplicate policy, settle window, hidden-file handling, and ignore patterns
* **Sorting Behavior**: Toggle exact file-type folders and chronological (`Year/Month`) sub-sorting, or run a Smart Scan to auto-detect existing Windows/OneDrive destinations
* **FreelanceDashboard Link**: Optionally point at a shared `freelance.db` to log organized files against your projects
* **Startup & Diagnostics**: Enable launch-at-login, or open the log file
* **Custom Destinations**: Leave a category blank to sort locally, or click "Browse" to set a global destination
* **Quit**: Right-click the tray icon and select "Quit Organizer" to safely stop the background thread

---

## Requirements

* Python 3.9+ for development
* Windows (the tray integration, startup registration via the registry, and log-file opening are all Windows-specific)
* PyQt6
* PyInstaller and Inno Setup 6 only for building the packaged app

See `requirements.txt` for the exact pinned dependency. Everything else the app uses (`sqlite3`, `winreg`, `logging`, `threading`) is part of the Python standard library — no extra installs needed for logging, startup registration, or the dashboard bridge.

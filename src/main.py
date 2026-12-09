"""Development and PyInstaller entry point.

The application lives in the `fileorganizer` package; this thin launcher
keeps `python src/main.py` working and gives the startup manager a stable
source-run target.
"""

from fileorganizer.main import main

if __name__ == "__main__":
    raise SystemExit(main())

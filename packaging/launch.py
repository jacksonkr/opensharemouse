"""Entry point for packaged builds (PyInstaller on Windows, py2app on macOS)."""

import sys

from opensharemouse.cli import main

if __name__ == "__main__":
    sys.exit(main())

"""Make OpenShareMouse an app you start without a terminal.

Windows: Start Menu shortcut + start at login (Startup folder), running with
         pythonw.exe so no console window appears.
macOS:   ~/Applications/OpenShareMouse.app + a LaunchAgent that opens it at
         login.  Accessibility / Input Monitoring permissions then belong to
         "OpenShareMouse" instead of Terminal.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional

from . import __version__, icons

APP_ID = "io.github.opensharemouse"


def _win_paths() -> tuple:
    programs = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
    return programs / "OpenShareMouse.lnk", programs / "Startup" / "OpenShareMouse.lnk"


def _ps_quote(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def _win_shortcut(lnk: Path, target: Path, args: str, icon: Path) -> None:
    script = (
        "$s = (New-Object -ComObject WScript.Shell).CreateShortcut(" + _ps_quote(lnk) + ");"
        "$s.TargetPath = " + _ps_quote(target) + ";"
        "$s.Arguments = " + _ps_quote(args) + ";"
        "$s.WorkingDirectory = " + _ps_quote(Path.home()) + ";"
        "$s.IconLocation = " + _ps_quote(icon) + ";"
        "$s.Description = 'Share mouse, keyboard and clipboard';"
        "$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                   check=True, capture_output=True)


def _mac_paths() -> tuple:
    return (Path.home() / "Applications" / "OpenShareMouse.app",
            Path.home() / "Library" / "LaunchAgents" / f"{APP_ID}.plist")


def _mac_icns(dest: Path, cache: Path) -> bool:
    if not shutil.which("iconutil"):
        return False
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "AppIcon.iconset"
        iconset.mkdir()
        for size in (16, 32, 128, 256):
            (iconset / f"icon_{size}x{size}.png").write_bytes(
                icons.png(icons.render("connected", size), size))
            if size * 2 <= 256:
                (iconset / f"icon_{size}x{size}@2x.png").write_bytes(
                    icons.png(icons.render("connected", size * 2), size * 2))
        return subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(dest)],
                              capture_output=True).returncode == 0


FROZEN = bool(getattr(sys, "frozen", False))


def _bundle_path() -> Optional[Path]:
    """The packaged .app this program runs from (macOS), if any."""
    for p in Path(sys.executable).resolve().parents:
        if p.suffix == ".app":
            return p
    return None


def in_msix() -> bool:
    """Running from an MSIX package (e.g. the Microsoft Store build)?"""
    if sys.platform != "win32":
        return False
    import ctypes
    length = ctypes.c_uint32(0)
    try:
        rc = ctypes.windll.kernel32.GetCurrentPackageFullName(ctypes.byref(length), None)
    except AttributeError:       # Windows 7
        return False
    return rc != 15700           # APPMODEL_ERROR_NO_PACKAGE


def install_packaged(config_path: Path, start_at_login: bool = True) -> list:
    """A packaged app is already installed (by its installer / store / the user
    dragging it to Applications): only add starting at login."""
    done = []
    if not start_at_login:
        return done
    if sys.platform == "win32":
        if in_msix():
            # the package's StartupTask starts it at login (on by default; the
            # user can turn it off in Settings > Apps > Startup)
            return done
        _, startup = _win_paths()
        exe = Path(sys.executable)
        _win_shortcut(startup, exe, f'--config "{config_path}"', exe)
        done.append(f"Starts at login: {startup}")
    elif sys.platform == "darwin":
        app = _bundle_path()
        if app is None:
            return done
        _, agent = _mac_paths()
        agent.parent.mkdir(parents=True, exist_ok=True)
        with open(agent, "wb") as f:
            plistlib.dump({"Label": APP_ID, "ProgramArguments": ["/usr/bin/open", "-a", str(app)],
                           "RunAtLoad": True}, f)
        done.append(f"Starts at login: {agent}")
    return done


def install(config_path: Path, start_at_login: bool = True) -> list:
    """Returns human-readable lines describing what was done."""
    if FROZEN:
        return install_packaged(config_path, start_at_login)
    done = []
    cache = config_path.parent / "icons"
    if sys.platform == "win32":
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        if not pythonw.exists():
            pythonw = Path(sys.executable)
        icon = icons.icon_file(cache, "connected", "ico")
        args = f'-m opensharemouse --config "{config_path}"'
        menu, startup = _win_paths()
        _win_shortcut(menu, pythonw, args, icon)
        done.append(f"Start Menu shortcut: {menu}")
        if start_at_login:
            _win_shortcut(startup, pythonw, args, icon)
            done.append(f"Starts at login: {startup}")
        return done

    if sys.platform == "darwin":
        app, agent = _mac_paths()
        contents = app / "Contents"
        (contents / "MacOS").mkdir(parents=True, exist_ok=True)
        (contents / "Resources").mkdir(parents=True, exist_ok=True)
        has_icon = _mac_icns(contents / "Resources" / "AppIcon.icns", cache)
        info = {
            "CFBundleName": "OpenShareMouse", "CFBundleDisplayName": "OpenShareMouse",
            "CFBundleIdentifier": APP_ID, "CFBundleExecutable": "OpenShareMouse",
            "CFBundlePackageType": "APPL", "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__, "LSMinimumSystemVersion": "11.0",
            "NSHighResolutionCapable": True,
        }
        if has_icon:
            info["CFBundleIconFile"] = "AppIcon"
        with open(contents / "Info.plist", "wb") as f:
            plistlib.dump(info, f)
        exe = contents / "MacOS" / "OpenShareMouse"
        exe.write_text("#!/bin/bash\n"
                       f'exec "{sys.executable}" -m opensharemouse --config "{config_path}" "$@"\n')
        exe.chmod(0o755)
        done.append(f"App: {app}")
        if start_at_login:
            agent.parent.mkdir(parents=True, exist_ok=True)
            with open(agent, "wb") as f:
                plistlib.dump({"Label": APP_ID, "ProgramArguments": ["/usr/bin/open", "-a", str(app)],
                               "RunAtLoad": True}, f)
            done.append(f"Starts at login: {agent}")
        return done

    raise SystemExit("--install is only supported on Windows and macOS")


def uninstall() -> list:
    removed = []
    if sys.platform == "win32":
        paths = _win_paths()
    elif sys.platform == "darwin":
        paths = _mac_paths()
    else:
        return removed
    for p in paths:
        if p.is_dir():
            shutil.rmtree(p)
            removed.append(str(p))
        elif p.exists():
            p.unlink()
            removed.append(str(p))
    return removed

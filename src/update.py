"""Updates the packaged app to the latest GitHub release, when asked to.

A running program cannot replace its own file, so the new version is saved in STAGING and started from there:
it waits for the old one to end, takes its place and starts again from the usual folder.
"""
import ctypes
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

from data import LOCAL, download

VERSION = "1.3.1"  # the release's tag is the same with a "v" in front: release.yml checks it
LATEST = "https://api.github.com/repos/vichaikj/deadlock-helper/releases/latest"
FILES = "https://github.com/vichaikj/deadlock-helper/releases/download/"
EXE = "DeadlockHelper.exe"
STAGING = LOCAL / "update"


def number(version):
    return tuple(int(n) for n in version.split("."))


def find():
    """(version, checksum of its exe) of the latest release, or None if it is not newer or cannot be read."""
    try:
        release = json.loads(download(LATEST))
        version = release["tag_name"].removeprefix("v")
        if number(version) > number(VERSION):
            return version, next(a["digest"] for a in release["assets"] if a["name"] == EXE)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration):
        pass
    return None


def clean():
    shutil.rmtree(STAGING, ignore_errors=True)


def prepare(version, digest):
    """Downloads a version. Returns its program."""
    content = download(f"{FILES}v{version}/{EXE}", 120)
    if digest != "sha256:" + hashlib.sha256(content).hexdigest():
        raise ValueError("The download is damaged.")
    clean()
    STAGING.mkdir(parents=True, exist_ok=True)
    exe = STAGING / EXE
    exe.write_bytes(content)
    return exe


def launch(*command):
    ctypes.windll.kernel32.SetDllDirectoryW(None)  # else the new program inherits, and may lock, this one's temporary folder
    # Without the variable, PyInstaller could take the new program for a part of this one.
    subprocess.Popen([str(c) for c in command], cwd=LOCAL, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})


def start(exe):
    """Starts the new version, which waits for this one to end: see take_over()."""
    # The parent is the exe's own process: it ends last, once it has deleted its temporary files.
    launch(exe, "--replace", sys.executable, os.getppid())


def wait_for_end(pid):
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.WaitForSingleObject.argtypes = wintypes.HANDLE, wintypes.DWORD
    process = kernel32.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE; None if it has already ended
    if process and kernel32.WaitForSingleObject(process, 30000):
        raise OSError("the old version is still running")


def beside(path, suffix):
    return path.with_name(path.name + suffix)


def delete(path):
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass  # still scanned by an antivirus: removed by the next update


def move(path, to, tries=20):
    """An antivirus may hold new files for a few seconds."""
    for left in reversed(range(tries)):
        try:
            return path.rename(to)
        except PermissionError:
            if not left:
                raise
            time.sleep(0.5)


def swap(source, exe):
    """Replaces the program exe with source. Puts it back if it fails."""
    new, old = beside(exe, ".new"), beside(exe, ".old")
    delete(old)
    try:
        shutil.copy2(source, new)  # the slow part, while nothing has changed yet
        move(exe, old)
        try:
            move(new, exe)
        except OSError:
            move(old, exe)
            raise
    except OSError:
        delete(new)
        raise
    delete(old)


def take_over(exe, pid):
    """Run by the new version, from STAGING."""
    try:
        wait_for_end(int(pid))
        swap(Path(sys.executable), Path(exe))
    except OSError as e:
        ctypes.windll.user32.MessageBoxW(None, f"The update could not be installed, so your version was kept: {e.strerror or e}.",
                                         "Deadlock Helper", 0x40030)  # MB_ICONWARNING | MB_TOPMOST
    launch(exe)

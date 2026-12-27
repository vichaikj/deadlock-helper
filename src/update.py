"""Updates the packaged app to the latest GitHub release, when asked to.

A running program cannot replace its own files, so the new version is unpacked in STAGING and started from there:
it waits for the old one to end, takes its place and starts again from the usual folder.
"""
import ctypes
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from ctypes import wintypes
from pathlib import Path

from data import LOCAL, download

VERSION = "1.1"  # the release's tag is the same with a "v" in front: release.yml checks it
LATEST = "https://api.github.com/repos/vichaikj/deadlock-helper/releases/latest"
FILES = "https://github.com/vichaikj/deadlock-helper/releases/download/"
ZIP, EXE = "DeadlockHelper.zip", "DeadlockHelper.exe"
STAGING = LOCAL / "update"


def number(version):
    return tuple(int(n) for n in version.split("."))


def find():
    """(version, checksum of its zip) of the latest release, or None if it is not newer or cannot be read."""
    try:
        release = json.loads(download(LATEST))
        version = release["tag_name"].removeprefix("v")
        if number(version) > number(VERSION):
            return version, next(a["digest"] for a in release["assets"] if a["name"] == ZIP)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, StopIteration):
        pass
    return None


def clean():
    shutil.rmtree(STAGING, ignore_errors=True)


def prepare(version, digest):
    """Downloads and unpacks a version. Returns its program."""
    content = download(f"{FILES}v{version}/{ZIP}", 120)
    if digest != "sha256:" + hashlib.sha256(content).hexdigest():
        raise ValueError("The download is damaged.")
    clean()
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        z.extractall(STAGING)
    return STAGING / "DeadlockHelper" / EXE


def launch(*command):
    # Without the variable, PyInstaller could take the new program for a part of this one.
    subprocess.Popen([str(c) for c in command], cwd=LOCAL, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})


def start(exe):
    """Starts the new version, which waits for this one to end: see take_over()."""
    launch(exe, "--replace", sys.executable, os.getpid())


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
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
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
    """Replaces the program exe and its _internal folder with those in source. Puts everything back if it fails."""
    pairs = (source / "_internal", exe.parent / "_internal"), (source / EXE, exe)
    changed = []
    for _, old in pairs:
        delete(beside(old, ".new"))
        delete(beside(old, ".old"))
    try:
        for new, old in pairs:  # the slow part, while nothing has changed yet
            (shutil.copytree if new.is_dir() else shutil.copy2)(new, beside(old, ".new"))
        for _, old in pairs:
            move(old, beside(old, ".old"))
            changed.append(old)
            move(beside(old, ".new"), old)
    except OSError:
        for old in changed:
            delete(old)
            move(beside(old, ".old"), old)
        for _, old in pairs:
            delete(beside(old, ".new"))
        raise
    for _, old in pairs:
        delete(beside(old, ".old"))


def take_over(exe, pid):
    """Run by the new version, from STAGING."""
    try:
        wait_for_end(int(pid))
        swap(Path(sys.executable).parent, Path(exe))
    except OSError as e:
        ctypes.windll.user32.MessageBoxW(None, f"The update could not be installed, so your version was kept: {e.strerror or e}.",
                                         "Deadlock Helper", 0x40030)  # MB_ICONWARNING | MB_TOPMOST
    launch(exe)

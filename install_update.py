"""Separate Windows executable. Only the signed application files are replaced."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import zipfile

import updater


def unpack(stage):
    release = updater.verify((stage / updater.MANIFEST).read_bytes())
    if not release.newer:
        raise ValueError("目标版本过旧")
    package = stage / "package.zip"
    updater.validate_file(package, release)
    new = stage / "new"
    new.mkdir()
    with zipfile.ZipFile(package) as archive:
        files, _ = updater.inspect_zip(archive)
        for item, rel in files:
            if rel.parts[0] not in updater.PROGRAM:
                continue
            dst = new / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(item) as source, dst.open("xb") as output:
                shutil.copyfileobj(source, output, 1024**2)
    if (new / "version.txt").read_text(encoding="ascii").strip() != release.version:
        raise ValueError("版本与清单不一致")
    return release


def switch(stage, run):
    """Only move owned files, never the containing directory or user data."""
    root, new, old = stage.parent, stage / "new", stage / "previous"
    old.mkdir()
    moved, installed = [], []
    try:
        for name in updater.PROGRAM:
            if (root / name).is_symlink() or (root / name).is_junction():
                raise ValueError("安装目录包含链接，已取消替换")
            (root / name).rename(old / name)
            moved.append(name)
            (new / name).rename(root / name)
            installed.append(name)
        run()
    except Exception:
        for name in reversed(installed):
            (root / name).rename(new / name)
        for name in reversed(moved):
            (old / name).rename(root / name)
        raise


def launch(root, *args):
    return subprocess.Popen([str(root / "EveryTime.exe"), *args], cwd=root,
                            env=dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1"))


def trial(stage, release):
    marker = stage / "ready"
    proc = launch(stage.parent, "--update-start", stage.name)
    for _ in range(450):
        if proc.poll() is not None:
            break
        if marker.is_file():
            try:
                if marker.read_text(encoding="ascii") == release.version:
                    return
            except OSError:
                pass
        time.sleep(.1)
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=10)
    raise RuntimeError("新版未能正常打开工作台")


def wait_for_exit(pid):
    import win32api
    import win32con
    import win32event
    import pywintypes
    try:
        handle = win32api.OpenProcess(win32con.SYNCHRONIZE, False, pid)
    except pywintypes.error as exc:
        if exc.winerror == 87:  # The launching process already exited.
            return
        raise
    try:
        if win32event.WaitForSingleObject(handle, 90000) != win32event.WAIT_OBJECT_0:
            raise TimeoutError("旧程序尚未退出")
    finally:
        handle.Close()


def main():
    if not getattr(sys, "frozen", False) or len(sys.argv) != 3 or sys.argv[1] != "--apply":
        return 2
    stage = Path(sys.executable).resolve().parent
    if not stage.name.startswith(".et-update-"):
        return 2
    root = stage.parent
    import msvcrt
    import ctypes
    with (root / ".et-update.lock").open("a+b") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            wait_for_exit(int(sys.argv[2]))
            if (root / "version.txt").read_text(encoding="ascii").strip() != updater.VERSION:
                raise ValueError("已安装的版本有变化")
        except Exception as exc:
            (stage / "error.txt").write_text(str(exc), encoding="utf-8")
            return 1
        try:
            release = unpack(stage)
            switch(stage, lambda: trial(stage, release))
        except Exception as exc:
            (stage / "error.txt").write_text(str(exc), encoding="utf-8")
            try:
                launch(root, "--update-failed", stage.name)
            except OSError:
                ctypes.windll.user32.MessageBoxW(0, "请保留此目录并检查更新备份\n" + str(stage), "EveryTime", 16)
            return 1
        (stage / "success").write_text(release.version, encoding="ascii")
        (stage / "package.zip").unlink(missing_ok=True)
        return 0


if __name__ == "__main__":
    sys.exit(main())

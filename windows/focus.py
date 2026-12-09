"""Focus helper. The parent's pipe closes on exit, including an unexpected exit."""
import json
import os
import queue
import sys
import threading
from pathlib import Path

import psutil
import win32api
import win32con
import win32gui
import win32process


def desktop_apps():
    result = {}
    own = psutil.Process()
    protected = {p.pid for p in [own, *own.parents()]}
    protected_names = {"explorer.exe", "windowsterminal.exe", "cmd.exe", "powershell.exe",
                       "pwsh.exe", "conhost.exe", "python.exe", "pythonw.exe", "llama-server.exe"}
    def collect(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd) or not win32gui.GetWindowText(hwnd):
            return
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if pid in protected:
            return
        try:
            proc = psutil.Process(pid)
            path = Path(proc.exe())
            if (path.name.lower() not in protected_names and not path.is_relative_to(Path(os.environ["WINDIR"]))
                    and proc.username() == own.username()):
                result[pid] = proc
        except (psutil.Error, OSError):
            pass
    win32gui.EnumWindows(collect, None)
    return result


def watchdog():
    commands = queue.Queue()
    def receive():
        try:
            for line in sys.stdin:
                commands.put(json.loads(line))
        finally:
            commands.put(None)
    threading.Thread(target=receive, daemon=True).start()
    paused = {}
    labels = {}
    def resume(root):
        labels.pop(root, None)
        for proc in reversed(paused.pop(root, [])):
            try:
                proc.resume()
            except psutil.Error:
                pass
    try:
        published = None
        while True:
            try:
                config = commands.get(timeout=.25)
                if config is None:
                    return
                if "resume" in config:
                    resume(config["resume"])
                else:
                    for pid in list(paused):
                        resume(pid)
                    protected = {p.pid for p in psutil.Process().parents()}
                    for pid, proc in (desktop_apps().items() if config else []):
                        try:
                            name = proc.name().casefold()
                            if name in config["excluded"] or (not config["all"] and name not in config["apps"]):
                                continue
                            group = [proc, *proc.children(recursive=True)]
                            if any(p.pid in protected or p.pid == os.getpid() for p in group):
                                continue
                            paused[pid] = []
                            for p in group:
                                if p.status() != psutil.STATUS_STOPPED:
                                    p.suspend()
                                    paused[pid].append(p)
                                    try:
                                        handle = win32api.OpenProcess(win32con.PROCESS_QUERY_INFORMATION |
                                                                      win32con.PROCESS_SET_QUOTA, False, p.pid)
                                        try:
                                            win32process.SetProcessWorkingSetSize(handle, -1, -1)
                                        finally:
                                            handle.Close()
                                    except (OSError, OverflowError):
                                        pass
                            if paused[pid]:
                                labels[pid] = proc.name()
                        except psutil.Error:
                            resume(pid)
            except queue.Empty:
                pass
            hwnd = win32gui.GetForegroundWindow()
            if hwnd:
                _, active = win32process.GetWindowThreadProcessId(hwnd)
                for root, group in list(paused.items()):
                    if any(p.pid == active for p in group):
                        resume(root)
            if labels != published:
                print(json.dumps(labels), flush=True)
                published = labels.copy()
    finally:
        for root in list(paused):
            resume(root)


if __name__ == "__main__":
    watchdog()

"""Starting focusfilter replaces a copy that is already running (any version, from
any folder). run.py calls stop_others() once it is ready to take over; start.ps1
runs this file before it changes the installed libraries, which the old copy has
open.

The old copy gets a Ctrl+C in its own window, so it shuts down normally and puts
the sound back the way it was. Only if that fails is it ended by force, and then
the sound is turned on here."""
import ctypes
import os
import subprocess
import sys
import time

try:
    import psutil
except ImportError:
    if __name__ != "__main__":
        raise
    sys.exit(1)  # damaged environment: start.ps1 is about to rebuild it


def _is_run_py(p):
    """A Python process running focusfilter's run.py (checked by content, since
    other projects have a run.py too)."""
    try:
        if not p.name().lower().startswith("python"):
            return False
        args = p.cmdline()[1:]
        script = next((a for a in args if not a.startswith("-")), "")
        if os.path.basename(script).lower() != "run.py":
            return False
        path = os.path.join(p.cwd(), script)
        with open(path, encoding="utf-8", errors="replace") as f:
            return "The live blocker." in f.read(400) and os.path.exists(
                os.path.join(os.path.dirname(path), "common.py"))
    except (psutil.Error, OSError):
        return False


def _folder(p):
    """The folder a running copy was started from ("" if it can't be read)."""
    try:
        script = next((a for a in p.cmdline()[1:] if not a.startswith("-")), "")
        return os.path.normcase(os.path.dirname(os.path.realpath(os.path.join(p.cwd(), script))))
    except (psutil.Error, OSError):
        return ""


def find_others(folder=None):
    me = psutil.Process()
    mine = {me.pid} | {p.pid for p in me.parents()} | {p.pid for p in me.children(recursive=True)}
    return [p for p in psutil.process_iter() if p.pid not in mine and _is_run_py(p)
            and (folder is None or _folder(p) == os.path.normcase(os.path.realpath(folder)))]


def _launchers(p):
    """The FocusFilter.exe / start.bat / start.ps1 processes above an old copy (they'd sit at a
    "press any key" or "terminate batch job?" prompt afterwards)."""
    out = []
    try:
        for q in p.parents():
            if q.name().lower().startswith("focusfilter"):  # also "FocusFilter (1).exe"
                out.append(q)
                continue
            if q.name().lower() not in ("cmd.exe", "powershell.exe", "pwsh.exe"):
                continue
            line = " ".join(q.cmdline()).lower()
            if "start.bat" in line or "start.ps1" in line:
                out.append(q)
    except psutil.Error:
        pass
    return out


def _same_console(pid):
    buf = (ctypes.c_ulong * 256)()
    n = ctypes.windll.kernel32.GetConsoleProcessList(buf, 256)
    return pid in list(buf[:min(n, 256)])


# runs in its own process, because it has to leave our console to join the other one
_CTRL_C = """
import ctypes, sys, time
k = ctypes.windll.kernel32
k.FreeConsole()
if not k.AttachConsole(int(sys.argv[1])): sys.exit(1)
k.SetConsoleCtrlHandler(None, True)
ok = k.GenerateConsoleCtrlEvent(0, 0)
time.sleep(0.3)
sys.exit(0 if ok else 1)
"""


def _unmute():
    try:
        from pycaw.pycaw import AudioUtilities
        AudioUtilities.GetSpeakers().EndpointVolume.SetMute(0, None)
    except Exception as e:
        print(f"Couldn't turn the sound back on ({e}). Check the volume icon.")


def stop_others(wait_s=8.0, folder=None):
    """Stop every other running copy (or only those running from folder). True if none is left."""
    old = find_others(folder)
    if not old:
        return True
    launchers = {q.pid: q for p in old for q in _launchers(p)}
    print("Another focusfilter is running: replacing it.", flush=True)
    for p in old:
        if p.is_running() and not _same_console(p.pid):
            subprocess.run([sys.executable, "-c", _CTRL_C, str(p.pid)],
                           creationflags=0x08000000, timeout=15)  # no window
            psutil.wait_procs(old, timeout=wait_s)
    left = [p for p in old if p.is_running()]
    for p in left:
        try:
            p.kill()
        except psutil.Error:
            pass
    if left:
        left = psutil.wait_procs(left, timeout=5)[1]
        _unmute()
    for q in launchers.values():
        try:
            q.kill()
        except psutil.Error:
            pass
    if left:
        print("Couldn't stop the old one. Close its window yourself.", flush=True)
        return False
    time.sleep(0.3)
    print("Old one stopped, sound restored.", flush=True)
    return True


if __name__ == "__main__":
    sys.exit(0 if stop_others(folder=sys.argv[1] if len(sys.argv) > 1 else None) else 3)  # 3 = still running (1 would be any crash)

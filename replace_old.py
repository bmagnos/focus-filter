"""Starting focusfilter replaces a copy that is already running (any version, from
any folder): "python run.py" or the packaged engine.exe. run.py calls stop_others()
once it is ready to take over. An installer or start.ps1 can do the same before it
changes the files the old copy has open:

    python replace_old.py [FOLDER]            only copies running from FOLDER
    engine.exe --stop-others [FOLDER]

The old copy is asked to quit through its app window's event, or gets a Ctrl+C in its
own console, so it shuts down normally and puts the sound back the way it was. Only if
that fails is it ended by force, and then the sound is turned on here."""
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


HELPERS = ("--ctrl-c", "--stop-others", "--check-setup")  # switches of run.py that don't block anything


def _is_engine(p):
    """The packaged program: an engine.exe with our files next to it."""
    try:
        if p.name().lower() != "engine.exe" or p.cmdline()[1:2] and p.cmdline()[1] in HELPERS:
            return False
        d = os.path.dirname(p.exe())
        return any(os.path.exists(os.path.join(d, sub, "paintings.json")) for sub in ("_internal", ""))
    except (psutil.Error, OSError):
        return False


def _in_folder(p, folder):
    """Does a running copy run from this folder? (engine.exe sits one folder deeper)"""
    d, want = _folder(p), os.path.normcase(os.path.realpath(folder))
    return d == want or _is_engine(p) and os.path.dirname(d) == want


def _folder(p):
    """The folder a running copy was started from ("" if it can't be read)."""
    try:
        if p.name().lower() == "engine.exe":
            return os.path.normcase(os.path.dirname(os.path.realpath(p.exe())))
        script = next((a for a in p.cmdline()[1:] if not a.startswith("-")), "")
        return os.path.normcase(os.path.dirname(os.path.realpath(os.path.join(p.cwd(), script))))
    except (psutil.Error, OSError):
        return ""


def _own():
    """This process, those that started it and those it started."""
    me = psutil.Process()
    return {me.pid} | {p.pid for p in me.parents()} | {p.pid for p in me.children(recursive=True)}


def find_others(folder=None):
    mine = _own()
    return [p for p in psutil.process_iter() if p.pid not in mine and (_is_run_py(p) or _is_engine(p))
            and (folder is None or _in_folder(p, folder))]


def _launchers(p):
    """The FocusFilter.exe / start.bat / start.ps1 processes above an old copy (they'd sit at a
    "press any key" or "terminate batch job?" prompt afterwards)."""
    out, mine = [], _own()
    try:
        for q in p.parents():
            if q.pid in mine or q.name().lower().startswith("focusfilter-setup"):
                continue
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


def _ctrl_c(pid):
    """Ctrl+C in the console of another process. Has to run in a process of its own,
    because it leaves our console to join the other one."""
    k = ctypes.windll.kernel32
    k.FreeConsole()
    if not k.AttachConsole(pid):
        return 1
    k.SetConsoleCtrlHandler(None, True)
    ok = k.GenerateConsoleCtrlEvent(0, 0)
    time.sleep(0.3)
    return 0 if ok else 1


def _send_ctrl_c(pid):
    # packaged, sys.executable is engine.exe: run.py passes the switch on to main()
    me = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, os.path.abspath(__file__)]
    subprocess.run([*me, "--ctrl-c", str(pid)], creationflags=0x08000000, timeout=15)  # no window


def _ask_to_quit(window):
    """Press "quit" for a copy that FocusFilter.exe (this process) started. True if it listens."""
    k = ctypes.windll.kernel32
    k.OpenEventW.restype = ctypes.c_void_p
    h = k.OpenEventW(2, False, f"Local\\FocusFilter-{window.pid}-quit")  # EVENT_MODIFY_STATE
    if not h:
        return False
    ok = k.SetEvent(ctypes.c_void_p(h))
    k.CloseHandle(ctypes.c_void_p(h))
    return bool(ok)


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
    started_by = {p.pid: _launchers(p) for p in old}
    launchers = {q.pid: q for qs in started_by.values() for q in qs}
    print("Another focusfilter is running: replacing it.", flush=True)
    for p in old:
        if p.is_running() and any([_ask_to_quit(q) for q in started_by[p.pid]]):
            psutil.wait_procs([p], timeout=wait_s)
        if p.is_running() and not _same_console(p.pid):
            _send_ctrl_c(p.pid)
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


def main(args):
    """Exit code. args: [FOLDER], --stop-others [FOLDER] or --ctrl-c PID."""
    if args[:1] == ["--ctrl-c"]:
        return _ctrl_c(int(args[1]))
    args = args[args[:1] == ["--stop-others"]:]
    return 0 if stop_others(folder=args[0] if args else None) else 3  # 3 = still running (1 would be any crash)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

# PyInstaller recipe for engine\engine.exe: ahead.py, its libraries, the newest models and the
# list of paintings in one folder. Called by build.ps1, which sets FOCUSFILTER_VERSION.
import os
import re
import sys
from importlib import metadata

from PyInstaller.utils.win32.versioninfo import (FixedFileInfo, StringFileInfo, StringStruct, StringTable,
                                                 VarFileInfo, VarStruct, VSVersionInfo)

ROOT = os.path.dirname(SPECPATH)
VERSION = os.environ["FOCUSFILTER_VERSION"]


def newest(kind):
    """models/<kind>_vN.onnx with the highest N. Refuses if a newer .pt was never exported."""
    found = {(int(m.group(1)), m.group(2)) for f in os.listdir(os.path.join(ROOT, "models"))
             if (m := re.fullmatch(rf"{kind}_v(\d+)\.(onnx|pt)", f))}
    n = max(n for n, _ in found)
    if (n, "onnx") not in found:
        raise SystemExit(f"models/{kind}_v{n}.pt has no .onnx yet: python tools/export_onnx.py")
    return os.path.join(ROOT, "models", f"{kind}_v{n}.onnx")


def licences():
    """The licence texts of everything that is included."""
    out = [(os.path.join(sys.base_prefix, "LICENSE.txt"), "licenses/python")]
    with open(os.path.join(SPECPATH, "requirements-build.txt"), encoding="utf-8") as f:
        names = re.findall(r"^([\w-]+)==", f.read(), re.M)
    with open(os.path.join(ROOT, "requirements-run.txt"), encoding="utf-8") as f:
        names += re.findall(r"^([\w-]+)==", f.read(), re.M)
    for name in names:
        for p in metadata.files(name) or []:
            if re.match(r"(licen[cs]e|copying|notice|thirdparty)", p.name, re.I) and not p.name.endswith((".py", ".pyc")):
                out.append((str(p.locate()), f"licenses/{name}"))
    return [(a, b) for a, b in out if os.path.isfile(a)]


a = Analysis(
    [os.path.join(ROOT, "ahead.py")],
    pathex=[ROOT],
    datas=[(newest("video"), "models"), (newest("audio"), "models"),
           (os.path.join(ROOT, "paintings.json"), ".")] + licences(),
    hiddenimports=[     # what PyInstaller doesn't find by itself
        "secrets",      # numpy.random's compiled part needs it
    ],
    excludes=[
        # training and data collection
        "torch", "torchvision", "av", "onnx", "onnxscript", "train", "collect", "breaks", "replay", "mine", "yt_dlp",
        # screen capture, overlay and hotkeys of run.py: the browser has no use for them
        "tkinter", "_tkinter", "PIL.ImageTk", "PIL.ImageGrab", "mss", "pynput", "pycaw", "comtypes", "soundcard", "psutil",
        # parts of the libraries that are never reached
        "numpy.f2py", "numpy.testing", "onnxruntime.quantization", "onnxruntime.tools", "onnxruntime.transformers",
        "PIL.AvifImagePlugin", "PIL._avif", "PIL.ImageQt", "setuptools", "pkg_resources",
        # only Windows' own curl goes online
        "ssl", "_ssl", "_hashlib",
        "asyncio", "multiprocessing", "sqlite3", "test", "unittest", "pydoc", "doctest", "lib2to3",
    ],
    noarchive=False,
    optimize=0,
)

UNUSED = re.compile("|".join((
    r"^cv2/opencv_videoio_ffmpeg.*\.dll$",             # video files; only pictures are read here
    r"^onnxruntime/capi/onnxruntime\.dll$",            # for C programs: the .pyd holds all of it
    r"^(libscipy_openblas|msvcp140-)[^/]*\.dll$",      # second copies, numpy loads those in numpy.libs
    r"^lib(crypto|ssl)-.*\.dll$",
)), re.I)


def used(entry):
    return not UNUSED.search(entry[0].replace("\\", "/"))


a.binaries = [b for b in a.binaries if used(b)]
a.datas = [d for d in a.datas if used(d)]

numbers = tuple(int(n) for n in VERSION.split(".")) + (0,)
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=numbers, prodvers=numbers, mask=0x3F, flags=0, OS=0x40004, fileType=1, subtype=0),
    kids=[StringFileInfo([StringTable("040904B0", [
        StringStruct("CompanyName", "bmagnos"),
        StringStruct("FileDescription", "FocusFilter engine"),
        StringStruct("FileVersion", VERSION),
        StringStruct("InternalName", "engine"),
        StringStruct("OriginalFilename", "engine.exe"),
        StringStruct("ProductName", "FocusFilter"),
        StringStruct("ProductVersion", VERSION)])]),
        VarFileInfo([VarStruct("Translation", [0x409, 0x4B0])])])

exe = EXE(
    PYZ(a.pure),
    a.scripts,
    exclude_binaries=True,
    name="engine",
    console=True,      # FocusFilter.exe starts it without a window and talks to it through stdin and stdout
    upx=False,         # packed programs look suspicious to antivirus software
    icon=os.path.join(ROOT, "launcher", "FocusFilter.ico"),
    version=version_info,
)
COLLECT(exe, a.binaries, a.datas, upx=False, name="engine")

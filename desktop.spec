# PyInstaller recipe for the desktop app: pyinstaller desktop.spec
import importlib.util
import sys

files = [("ui/*.html", "ui"), ("ui/*.css", "ui"), ("ui/*.js", "ui")]
files += [(f"web/{name}", "web") for name in ("logo-mono.svg", "logo-mono-dark.svg", "icon.svg", "gaming-pc.webp", "topography-bg.js")]

# Borrowed scripts may use any of Python's own library, not only the parts AnyGPU uses itself.
skip = {"antigravity", "this", "idlelib", "tkinter", "turtle", "turtledemo", "test", "lib2to3", "ensurepip", "venv", "pydoc_data"}
standard = sorted(name for name in sys.stdlib_module_names if not name.startswith("_") and name not in skip and importlib.util.find_spec(name))

parts = Analysis(["desktop.py"], pathex=["."], datas=files, hiddenimports=standard + ["uvicorn.protocols.websockets.websockets_impl",
                 "uvicorn.protocols.http.h11_impl", "uvicorn.loops.asyncio"], excludes=["tkinter", "pytest"])
archive = PYZ(parts.pure)
icon = "desktop.icns" if sys.platform == "darwin" else "web/favicon.ico"
program = EXE(archive, parts.scripts, [], exclude_binaries=True, name="AnyGPU", console=False, icon=icon)
folder = COLLECT(program, parts.binaries, parts.datas, name="AnyGPU")
if sys.platform == "darwin":
    app = BUNDLE(folder, name="AnyGPU.app", icon=icon, bundle_identifier="io.github.yesyesyesyesone.anygpu", version="1.0.0", info_plist={
        "NSHighResolutionCapable": True,
        "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True},
        "NSLocalNetworkUsageDescription": "Lets people on your Wi-Fi join when you turn on Share on My Wi-Fi.",
        "LSMinimumSystemVersion": "12.0",
    })

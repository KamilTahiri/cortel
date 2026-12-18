"""`cortel app` and `install-shortcut`: the read-only dashboard as a native desktop app.

The app runs the same stdlib UI server as `cortel ui` (127.0.0.1, ephemeral port, GET only) on a
daemon thread and shows it in a native window through pywebview, an optional dependency
(`pip install -e ".[desktop]"`): Edge WebView2 on Windows, WebKit on macOS, GTK or Qt WebKit on Linux.
Nothing here is imported by the MCP server or by `cortel ui`.

Windows touches, all through ctypes and each behind `sys.platform == "win32"` (no-ops elsewhere):
* an explicit AppUserModelID, so the window groups under the Start Menu/Desktop shortcut (same ID) and
  shows the brain icon in the taskbar instead of Python's, and can be pinned;
* the brain .ico on the window (WM_SETICON small + big);
* a dark/light native title bar (DWMWA_USE_IMMERSIVE_DARK_MODE) that follows the page's theme toggle;
* one instance per user session: a second launch brings the open window to the front;
* Start Menu/Desktop .lnk shortcuts (`install-shortcut`, pywin32).

The page's theme lives in localStorage, which is per origin, and the origin's port changes every launch.
So the explicit theme choice is also kept in desktop.json in `data_dir()` (%LOCALAPPDATA%\\Cortel on
Windows) and handed to the page as `?theme=`; the web view's profile lives next to it in WebView2/. A
desktop.json left by a pre-rename app (%LOCALAPPDATA%\\Engram or \\SecondBrain) is copied over once, so
the saved theme survives.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from pathlib import Path

from cortel.config import ASSETS_DIR, PROJECT_ROOT, Settings, is_source_checkout

log = logging.getLogger(__name__)

APP_ID = "Cortel.Desktop.App"
TITLE = "Cortel"
SIZE, MIN_SIZE = (1360, 860), (960, 640)
ICON = ASSETS_DIR / "brain-mark.ico"
INSTALL_HINT = ('The desktop app needs pywebview: install Cortel with the [desktop] extra, e.g.  '
                'uv tool install "cortel[desktop] @ git+https://github.com/KamilTahiri/cortel"')
THEMES = ("dark", "light")
BACKGROUND = {"dark": "#130E12", "light": "#FAF0F3"}  # ui.html --bg, so the window never flashes white
_MUTEX_NAME = "Local\\" + APP_ID

# Runs in the page after each load: reports the applied theme (and the user's explicit choice, if any)
# to Python whenever <html data-theme> changes, once the pywebview bridge is ready.
THEME_WATCH_JS = """
(() => {
  if (window.__sbThemeWatch) return; window.__sbThemeWatch = true;
  const send = () => {
    const api = window.pywebview && window.pywebview.api;
    if (!api || !api.set_theme) return;
    let saved = null; try { saved = localStorage.getItem("sb-theme"); } catch (e) {}
    api.set_theme(document.documentElement.dataset.theme || "", saved || "");
  };
  new MutationObserver(send).observe(document.documentElement, {attributes: true, attributeFilter: ["data-theme"]});
  if (window.pywebview && window.pywebview.api && window.pywebview.api.set_theme) send();
  else window.addEventListener("pywebviewready", send, {once: true});
})();
"""


# ---------------------------------------------------------------------------------------------- state
# The app's folders before the renames to Engram (0.9) and Cortel, newest first. The desktop app was
# Windows-only before Cortel, so there is nothing to migrate on other systems.
LEGACY_DIR_NAMES = ("Engram", "SecondBrain")


def _local_appdata() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local"))


def data_dir() -> Path:
    """Per-user app state: %LOCALAPPDATA%\\Cortel, ~/Library/Application Support/Cortel on macOS,
    $XDG_CONFIG_HOME/cortel on Linux."""
    if sys.platform == "win32":
        return _local_appdata() / "Cortel"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Cortel"
    return Path(os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")) / "cortel"


def legacy_prefs_paths() -> list[Path]:
    if sys.platform != "win32":
        return []
    return [_local_appdata() / name / "desktop.json" for name in LEGACY_DIR_NAMES]


def migrate_legacy_prefs(dest: Path | None = None, legacy: Path | None = None) -> bool:
    """Copy desktop.json from the newest pre-rename folder once (never overwrites, never deletes the old
    one)."""
    dest = dest or prefs_path()
    if dest.exists():
        return False
    for source in ([legacy] if legacy else legacy_prefs_paths()):
        theme = load_theme(source)
        if theme is None:
            continue
        try:
            save_theme(dest, theme)
        except OSError:
            log.warning("could not migrate %s", source)
            return False
        return True
    return False


def webview_dir() -> Path:
    return data_dir() / "WebView2"


def prefs_path() -> Path:
    return data_dir() / "desktop.json"


def load_theme(path: Path) -> str | None:
    try:
        theme = json.loads(path.read_text(encoding="utf-8")).get("theme")
    except (OSError, ValueError, AttributeError):
        return None
    return theme if theme in THEMES else None


def save_theme(path: Path, theme: str) -> None:
    if theme not in THEMES or load_theme(path) == theme:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"theme": theme}), encoding="utf-8")
    os.replace(tmp, path)  # atomic: a crash never leaves half a file


def system_theme() -> str:
    """The OS app theme (Windows AppsUseLightTheme, macOS AppleInterfaceStyle), used until the page
    reports its own. Dark elsewhere, which is also the page's default."""
    if sys.platform == "darwin":
        import subprocess

        try:
            out = subprocess.run(["defaults", "read", "-g", "AppleInterfaceStyle"], capture_output=True,
                                 text=True, timeout=2)
        except (OSError, subprocess.SubprocessError):
            return "dark"
        return "dark" if "dark" in out.stdout.lower() else "light"  # key absent = light mode
    if sys.platform != "win32":
        return "dark"
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return "light" if winreg.QueryValueEx(key, "AppsUseLightTheme")[0] else "dark"
    except OSError:
        return "dark"


def page_url(port: int, theme: str | None) -> str:
    return f"http://127.0.0.1:{port}/" + (f"?theme={theme}" if theme in THEMES else "")


# ---------------------------------------------------------------------------------------------- win32
def _user32():
    import ctypes
    from ctypes import wintypes

    u = ctypes.WinDLL("user32", use_last_error=True)
    u.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    u.SendMessageW.restype = ctypes.c_ssize_t
    u.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                             wintypes.UINT]
    u.LoadImageW.restype = wintypes.HANDLE
    u.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                               ctypes.c_int, wintypes.UINT]
    u.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    u.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    u.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    u.IsIconic.argtypes = [wintypes.HWND]
    u.SetForegroundWindow.argtypes = [wintypes.HWND]
    return u


def set_app_user_model_id(app_id: str = APP_ID) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    return ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(ctypes.c_wchar_p(app_id)) == 0


def apply_icon(hwnd: int, icon: Path = ICON) -> bool:
    """WM_SETICON with the .ico frame Windows wants for each slot (16/24 px small, 32/48 px big)."""
    if sys.platform != "win32" or not hwnd or not icon.is_file():
        return False
    u = _user32()
    WM_SETICON, ICON_SMALL, ICON_BIG = 0x0080, 0, 1
    IMAGE_ICON, LR_LOADFROMFILE = 1, 0x10
    SM_CXSMICON, SM_CXICON = 49, 11
    ok = True
    for slot, metric in ((ICON_SMALL, SM_CXSMICON), (ICON_BIG, SM_CXICON)):
        px = u.GetSystemMetrics(metric)
        handle = u.LoadImageW(None, str(icon), IMAGE_ICON, px, px, LR_LOADFROMFILE)
        if handle:
            u.SendMessageW(hwnd, WM_SETICON, slot, handle)  # the window keeps the icon for its lifetime
        ok = ok and bool(handle)
    return ok


def set_title_bar_theme(hwnd: int, dark: bool) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    import ctypes
    from ctypes import wintypes

    dwm = ctypes.WinDLL("dwmapi")
    dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
    value = ctypes.c_int(1 if dark else 0)
    ok = False
    for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE; 19 on Windows 10 before 20H1
        if dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value), ctypes.sizeof(value)) == 0:
            ok = True
            break
    # Windows 10 repaints the caption only on a frame change; Windows 11 already did.
    SWP = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|NOACTIVATE|FRAMECHANGED
    _user32().SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP)
    return ok


def find_app_window(pid: int | None = None) -> int:
    """Top-level window titled TITLE (of process `pid`, if given); 0 if none."""
    if sys.platform != "win32":
        return 0
    import ctypes
    from ctypes import wintypes

    u = _user32()
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        buf = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(hwnd, buf, 256)
        if buf.value != TITLE:
            return True
        u.GetClassNameW(hwnd, buf, 256)
        if not buf.value.startswith("WindowsForms"):
            return True
        owner = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if pid is None or owner.value == pid:
            found.append(hwnd)
            return False
        return True

    u.EnumWindows(visit, 0)
    return found[0] if found else 0


def acquire_single_instance():
    """A per-session named mutex; None when another instance already holds it."""
    if sys.platform != "win32":
        return True
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateMutexW.restype = wintypes.HANDLE
    handle = k.CreateMutexW(None, False, _MUTEX_NAME)
    if handle and ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        k.CloseHandle(handle)
        return None
    return handle or True  # if the mutex cannot be made, just run


def release_single_instance(handle) -> None:
    if sys.platform == "win32" and handle not in (None, True):
        import ctypes

        ctypes.windll.kernel32.CloseHandle(handle)


def focus_existing() -> bool:
    hwnd = find_app_window()
    if not hwnd:
        return False
    u = _user32()
    if u.IsIconic(hwnd):
        u.ShowWindow(hwnd, 9)  # SW_RESTORE
    return bool(u.SetForegroundWindow(hwnd))


def report(message: str) -> None:
    """stderr in a console; a message box under pythonw.exe (no console to print to)."""
    if sys.stderr is not None:
        print(message, file=sys.stderr)
    elif sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, TITLE, 0x40)  # MB_ICONINFORMATION


def import_webview():
    try:
        import webview
    except ImportError:
        return None
    return webview


# ---------------------------------------------------------------------------------------------- app
class Bridge:
    """Exposed to the page as `window.pywebview.api` (public methods only)."""

    def __init__(self, on_theme):
        self._on_theme = on_theme

    def set_theme(self, theme: str, saved: str = "") -> None:
        if theme in THEMES:
            self._on_theme(theme, saved if saved in THEMES else None)


def _native_hwnd(window) -> int:
    if sys.platform != "win32":
        return 0  # no HWND: the icon and title bar are left to the OS and pywebview
    try:
        return int(window.native.Handle.ToInt64())
    except Exception:  # pywebview internals changed: look the window up by title instead
        return find_app_window(os.getpid())


def run(settings: Settings, debug: bool = False, webview=None) -> int:
    webview = webview or import_webview()
    if webview is None:
        report(INSTALL_HINT)
        return 2
    instance = acquire_single_instance()
    if instance is None:
        focus_existing()
        return 0

    from cortel.ui import make_server

    set_app_user_model_id()
    httpd = make_server(settings, port=0)
    server = threading.Thread(target=httpd.serve_forever, name="cortel-ui", daemon=True)
    server.start()
    prefs = prefs_path()
    migrate_legacy_prefs(prefs)
    saved = load_theme(prefs)
    initial = saved or system_theme()
    state = {"hwnd": 0, "theme": initial}
    lock = threading.Lock()

    def sync_title_bar() -> None:
        with lock:
            if state["hwnd"]:
                set_title_bar_theme(state["hwnd"], state["theme"] == "dark")

    def on_theme(theme: str, chosen: str | None) -> None:
        state["theme"] = theme
        sync_title_bar()
        if chosen:
            try:
                save_theme(prefs, chosen)
            except OSError:
                log.warning("could not save the theme to %s", prefs)

    window = webview.create_window(
        TITLE, page_url(httpd.server_address[1], saved), js_api=Bridge(on_theme),
        width=SIZE[0], height=SIZE[1], min_size=MIN_SIZE, background_color=BACKGROUND[initial],
        text_select=True)

    def on_native() -> None:  # before_show and shown: icon and caption are right before the first paint
        hwnd = _native_hwnd(window)
        if hwnd and hwnd != state["hwnd"]:
            state["hwnd"] = hwnd
            apply_icon(hwnd)
        sync_title_bar()

    window.events.before_show += on_native
    window.events.shown += on_native
    window.events.loaded += lambda: window.evaluate_js(THEME_WATCH_JS)

    try:
        webview_dir().mkdir(parents=True, exist_ok=True)
        webview.start(gui="edgechromium" if sys.platform == "win32" else None, debug=debug,
                      private_mode=False, storage_path=str(webview_dir()),
                      icon=str(ICON) if ICON.is_file() else None)
    finally:
        httpd.shutdown()
        httpd.server_close()
        server.join(timeout=5)
        release_single_instance(instance)
    return 0


# ---------------------------------------------------------------------------------------------- shortcut
def pythonw_path() -> Path:
    """The windowless interpreter of this environment (the repo's .venv when run from it)."""
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return candidate if candidate.is_file() else exe


def shortcut_spec(extra_args: list[str] | None = None) -> dict:
    args = ["-m", "cortel", *(extra_args or []), "app"]
    return {
        "target": str(pythonw_path()),
        "arguments": " ".join(f'"{a}"' if " " in a else a for a in args),
        "workdir": str(PROJECT_ROOT if is_source_checkout() else Path.home()),
        "icon": str(ICON),
        "description": "Cortel: read-only memory dashboard",
        "app_id": APP_ID,
    }


def shortcut_unsupported_message(platform: str | None = None) -> str:
    """What `install-shortcut` says outside Windows, where .lnk shortcuts do not exist."""
    platform = platform or sys.platform
    system = {"darwin": "macOS"}.get(platform, "Linux" if platform.startswith("linux") else platform)
    lines = [f"install-shortcut creates Windows Start Menu/Desktop shortcuts; there is nothing to install on "
             f"{system}.", "The desktop app works here too: run  cortel app  (needs the [desktop] extra)."]
    if platform == "darwin":
        lines.append("Tip: keep it in the Dock while it runs (right-click the icon > Options > Keep in Dock).")
    elif platform.startswith("linux"):
        lines.append("Tip: for a launcher entry, add ~/.local/share/applications/cortel.desktop with "
                     "Exec=cortel-app and Type=Application.")
    return "\n".join(lines)


def shortcut_dirs(desktop: bool, start_menu: bool) -> list[Path]:
    from win32com.shell import shell, shellcon

    dirs = []
    if start_menu:
        dirs.append(Path(shell.SHGetKnownFolderPath(shellcon.FOLDERID_Programs)))
    if desktop:  # may be redirected (OneDrive), so ask Windows rather than assume ~/Desktop
        dirs.append(Path(shell.SHGetKnownFolderPath(shellcon.FOLDERID_Desktop)))
    return dirs


def write_shortcut(path: Path, spec: dict) -> None:
    """A .lnk through IShellLink, carrying the app's AppUserModelID so the running window and a pinned
    taskbar icon are the same app."""
    import pythoncom
    from win32com.propsys import propsys, pscon
    from win32com.shell import shell

    pythoncom.CoInitialize()
    try:
        link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                          shell.IID_IShellLink)
        link.SetPath(spec["target"])
        link.SetArguments(spec["arguments"])
        link.SetWorkingDirectory(spec["workdir"])
        link.SetIconLocation(spec["icon"], 0)
        link.SetDescription(spec["description"])
        store = link.QueryInterface(propsys.IID_IPropertyStore)
        store.SetValue(pscon.PKEY_AppUserModel_ID, propsys.PROPVARIANTType(spec["app_id"], pythoncom.VT_LPWSTR))
        store.Commit()
        path.parent.mkdir(parents=True, exist_ok=True)
        link.QueryInterface(pythoncom.IID_IPersistFile).Save(str(path), 0)
    finally:
        pythoncom.CoUninitialize()


def install_shortcuts(desktop: bool, start_menu: bool, extra_args: list[str] | None = None,
                      dirs=shortcut_dirs, writer=write_shortcut) -> list[Path]:
    if not desktop and not start_menu:
        desktop = start_menu = True
    spec = shortcut_spec(extra_args)
    paths = [d / f"{TITLE}.lnk" for d in dirs(desktop, start_menu)]
    for path in paths:
        writer(path, spec)
    return paths

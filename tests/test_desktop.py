"""Desktop app: .ico build, `app` command (window wiring, missing pywebview, single instance), shortcuts."""

import http.client
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

from cortel import cli, desktop

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------------------------------------------ icon
@pytest.fixture(scope="module")
def build_logo():
    pytest.importorskip("PIL")
    spec = importlib.util.spec_from_file_location("build_logo", ROOT / "scripts" / "build_logo.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _hairline_master():
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for i in range(6):  # 2 px lines: they vanish in a plain downscale to 16 px
        d.line([(40, 60 + 70 * i), (470, 400 - 50 * i)], fill=(238, 150, 174, 255), width=2)
    return img


def test_ico_has_every_size_with_hinted_small_frames(build_logo, tmp_path):
    from PIL import Image

    out = build_logo.build_ico(_hairline_master(), tmp_path / "mark.ico")
    ico = Image.open(out)
    assert ico.info["sizes"] == {(s, s) for s in (16, 24, 32, 48, 64, 128, 256)}
    ico.size = (16, 16)
    small = ico.copy().getchannel("A")
    naive = _hairline_master().resize((16, 16), Image.LANCZOS).getchannel("A")
    strong = lambda a: sum(v > 128 for v in a.tobytes())  # noqa: E731
    assert strong(small) > strong(naive) and strong(small) > 0


def test_committed_ico_matches_the_build_sizes():
    from PIL import Image

    pytest.importorskip("PIL")
    assert Image.open(ROOT / "src" / "cortel" / "assets" / "brain-mark.ico").info["sizes"] == {
        (s, s) for s in (16, 24, 32, 48, 64, 128, 256)}


# ------------------------------------------------------------------------------------------------ app
def test_app_without_pywebview_prints_install_hint(monkeypatch, capsys):
    monkeypatch.setattr(desktop, "import_webview", lambda: None)
    assert cli.main(["app"]) == 2
    err = capsys.readouterr().err
    assert "[desktop]" in err and "Traceback" not in err


def test_app_help_lists_debug_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(["app", "--help"])
    assert exc.value.code == 0 and "--debug" in capsys.readouterr().out


class _Event:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, fn):
        self.handlers.append(fn)
        return self


class _FakeWebview:
    """Stands in for pywebview: records the window and, inside start(), fetches the live page."""

    def __init__(self):
        self.window_args = self.start_args = self.page = None

    def create_window(self, title, url, **kw):
        self.window_args = {"title": title, "url": url, **kw}
        win = type("W", (), {})()
        win.events = type("E", (), {})()
        for name in ("before_show", "shown", "loaded"):
            setattr(win.events, name, _Event())
        win.evaluate_js = lambda js: None
        self.window = win
        return win

    def start(self, **kw):
        self.start_args = kw
        host = self.window_args["url"].split("/")[2]
        c = http.client.HTTPConnection(host, timeout=5)
        c.request("GET", "/")
        r = c.getresponse()
        self.page = (r.status, r.read())
        c.close()


@pytest.fixture
def app_env(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    monkeypatch.setattr(desktop, "acquire_single_instance", lambda: True)
    monkeypatch.setattr(desktop, "set_app_user_model_id", lambda *a: True)
    return tmp_path


def test_app_serves_loopback_page_in_a_sized_window_and_stops_the_server(app_env, settings):
    fake = _FakeWebview()
    assert desktop.run(settings, webview=fake) == 0
    w, s = fake.window_args, fake.start_args
    assert w["title"] == "Cortel" and w["url"].startswith("http://127.0.0.1:")
    assert (w["width"], w["height"], w["min_size"]) == (1360, 860, (960, 640))
    assert fake.page[0] == 200 and b"<title>" in fake.page[1]
    assert s["private_mode"] is False
    assert Path(s["storage_path"]) == desktop.webview_dir()
    if sys.platform == "win32":
        assert desktop.webview_dir() == app_env / "lad" / "Cortel" / "WebView2"
        assert s["gui"] == "edgechromium"
    else:
        assert s["gui"] is None  # pywebview picks WebKit (macOS) or GTK/Qt (Linux)
    assert all(fake.window.events.before_show.handlers + fake.window.events.loaded.handlers)
    with pytest.raises(OSError):  # the window closed, so the server is gone
        http.client.HTTPConnection(w["url"].split("/")[2], timeout=2).request("GET", "/")


def test_saved_theme_is_handed_to_the_page_and_bridge_persists_choices(app_env, settings):
    prefs = desktop.prefs_path()
    desktop.save_theme(prefs, "light")
    fake = _FakeWebview()
    desktop.run(settings, webview=fake)
    assert fake.window_args["url"].endswith("/?theme=light")
    assert fake.window_args["background_color"] == desktop.BACKGROUND["light"]
    bridge = fake.window_args["js_api"]
    bridge.set_theme("dark", "dark")
    assert desktop.load_theme(prefs) == "dark"
    bridge.set_theme("light", "")  # system theme followed, no explicit choice: nothing saved
    bridge.set_theme("evil", "evil")
    assert desktop.load_theme(prefs) == "dark"
    assert [k for k in vars(type(bridge)) if not k.startswith("_")] == ["set_theme", "open_memory", "reveal_memory"]


def test_load_theme_ignores_bad_files(tmp_path):
    p = tmp_path / "desktop.json"
    assert desktop.load_theme(p) is None
    p.write_text("{not json", encoding="utf-8")
    assert desktop.load_theme(p) is None
    p.write_text(json.dumps({"theme": "neon"}), encoding="utf-8")
    assert desktop.load_theme(p) is None


def test_second_instance_focuses_the_first_and_exits(monkeypatch, settings):
    monkeypatch.setattr(desktop, "acquire_single_instance", lambda: None)
    focused = []
    monkeypatch.setattr(desktop, "focus_existing", lambda: focused.append(1) or True)
    fake = _FakeWebview()
    assert desktop.run(settings, webview=fake) == 0
    assert focused == [1] and fake.window_args is None


def test_core_modules_do_not_import_pywebview():
    code = "import sys, cortel.cli, cortel.ui, cortel.server; print('webview' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, timeout=120)
    assert out.returncode == 0 and out.stdout.strip() == "False", out.stderr


# ------------------------------------------------------------------------------------------------ shortcut
def _collect():
    written = {}
    dirs = lambda desk, start: [Path(n) for n, on in (("start", start), ("desk", desk)) if on]  # noqa: E731
    return written, dirs, lambda path, spec: written.__setitem__(path, spec)


@pytest.mark.parametrize("desk, start, expected", [
    (False, False, {"start", "desk"}), (True, False, {"desk"}), (False, True, {"start"}), (True, True, {"start", "desk"})])
def test_install_shortcuts_locations(desk, start, expected):
    written, dirs, writer = _collect()
    paths = desktop.install_shortcuts(desk, start, dirs=dirs, writer=writer)
    assert {p.parent.name for p in paths} == expected and all(p.name == "Cortel.lnk" for p in paths)
    assert set(written) == set(paths)


def test_shortcut_spec_launches_app_windowless():
    spec = desktop.shortcut_spec(["--vault", r"C:\My Vault"])
    assert Path(spec["target"]).name.lower() in {"pythonw.exe", Path(sys.executable).name.lower()}
    assert spec["arguments"] == r'-m cortel --vault "C:\My Vault" app'
    assert Path(spec["workdir"]) == ROOT and spec["icon"].endswith("brain-mark.ico")
    assert spec["app_id"] == desktop.APP_ID


def test_cli_install_shortcut_forwards_vault(monkeypatch, capsys, tmp_path):
    if sys.platform != "win32":
        assert cli.main(["install-shortcut"]) == 0
        assert "cortel app" in capsys.readouterr().out
        return
    calls = []
    monkeypatch.setattr(desktop, "install_shortcuts",
                        lambda d, s, extra: calls.append((d, s, extra)) or [tmp_path / "x.lnk"])
    assert cli.main(["--vault", str(tmp_path), "install-shortcut", "--desktop"]) == 0
    assert calls == [(True, False, ["--vault", str(tmp_path.resolve())])]
    assert "created" in capsys.readouterr().out


@pytest.mark.skipif(sys.platform != "win32", reason="Windows shell links")
def test_write_shortcut_round_trips_with_app_user_model_id(tmp_path):
    pythoncom = pytest.importorskip("pythoncom")
    from win32com.propsys import propsys, pscon
    from win32com.shell import shell

    spec = desktop.shortcut_spec()
    path = tmp_path / "links" / "Cortel.lnk"
    desktop.write_shortcut(path, spec)
    pythoncom.CoInitialize()
    try:
        link = pythoncom.CoCreateInstance(shell.CLSID_ShellLink, None, pythoncom.CLSCTX_INPROC_SERVER,
                                          shell.IID_IShellLink)
        link.QueryInterface(pythoncom.IID_IPersistFile).Load(str(path))
        assert Path(link.GetPath(0)[0]) == Path(spec["target"])
        assert link.GetArguments() == "-m cortel app"
        assert Path(link.GetWorkingDirectory()) == ROOT
        assert Path(link.GetIconLocation()[0]) == Path(spec["icon"])
        store = link.QueryInterface(propsys.IID_IPropertyStore)
        assert store.GetValue(pscon.PKEY_AppUserModel_ID).GetValue() == desktop.APP_ID
    finally:
        pythoncom.CoUninitialize()


# ------------------------------------------------------------------------------------------ open / reveal
from cortel.models import Memory  # noqa: E402
from cortel.parser import write_file  # noqa: E402


def _vault(tmp_path):
    vault = tmp_path / "vault"
    mem = Memory(id="dec_abc123", title="T", type="decision", project="P", status="active",
                 created="2026-01-01T00:00:00Z", updated="2026-01-01T00:00:00Z", summary="s", body="b")
    path = vault / "P" / "dec_abc123_t.md"
    write_file(path, mem)
    return vault, path


def _actions(vault, origin=True):
    calls = []
    fa = desktop.FileActions(vault, lambda: origin, opener=lambda p: calls.append(("open", p)),
                             revealer=lambda p: calls.append(("reveal", p)))
    return fa, calls


def test_open_and_reveal_resolve_the_id_inside_the_vault(tmp_path):
    vault, path = _vault(tmp_path)
    fa, calls = _actions(vault)
    assert fa.open("dec_abc123") == {"ok": True} and fa.reveal("dec_abc123") == {"ok": True}
    assert calls == [("open", path.resolve()), ("reveal", path.resolve())]


@pytest.mark.parametrize("bad", ["../../etc/passwd", "C:\\Windows\\win.ini", "dec_abc123/../x", "", None, 42,
                                 "dec_zzz999", "dec_abc1234"])
def test_anything_but_a_known_id_is_refused(tmp_path, bad):
    vault, _ = _vault(tmp_path)
    fa, calls = _actions(vault)
    res = fa.open(bad)
    assert res["ok"] is False and calls == []


def test_refused_when_the_window_left_our_page(tmp_path):
    vault, _ = _vault(tmp_path)
    fa, calls = _actions(vault, origin=False)
    assert fa.reveal("dec_abc123") == {"ok": False, "error": "refused: the window is not showing Cortel"}
    assert calls == []


def test_containment_rejects_outside_files_and_symlinks(tmp_path):
    vault, path = _vault(tmp_path)
    outside = tmp_path / "secret.md"
    outside.write_text("x", encoding="utf-8")
    assert desktop.contained(vault, path) == path.resolve()
    for bad in (outside, vault / ".." / "secret.md", vault, vault / "P"):
        with pytest.raises(ValueError):
            desktop.contained(vault, bad)
    (vault / "notes.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ValueError, match="Markdown"):
        desktop.contained(vault, vault / "notes.txt")
    if sys.platform == "win32":  # same file, different case: still inside
        assert desktop.contained(Path(str(vault).upper()), path) == path.resolve()
    link = vault / "P" / "dec_def456_link.md"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks need Developer Mode or admin rights on Windows")
    with pytest.raises(ValueError, match="outside"):
        desktop.contained(vault, link)


def test_the_bridge_is_wired_in_the_app_and_checks_the_origin(app_env, settings):
    fake = _FakeWebview()
    assert desktop.run(settings, webview=fake) == 0
    bridge = fake.window_args["js_api"]
    url = fake.window_args["url"]
    assert bridge.open_memory("dec_000000")["ok"] is False  # the fake window has no URL: refused
    fake.window.get_current_url = lambda: "https://evil.example/"
    assert "refused" in bridge.reveal_memory("dec_000000")["error"]
    fake.window.get_current_url = lambda: url
    assert "not in the vault" in bridge.reveal_memory("dec_000000")["error"]
    assert desktop.Bridge(lambda *a: None).open_memory("x") == {"ok": False, "error": "not available"}


def test_no_http_route_exposes_file_actions(settings):
    from cortel.ui import make_server
    import threading

    httpd = make_server(settings, port=0)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        host = f"127.0.0.1:{httpd.server_address[1]}"
        for method, path in (("GET", "/api/open_memory?id=dec_abc123"), ("GET", "/api/reveal_memory?id=x"),
                             ("POST", "/api/open_memory")):
            c = http.client.HTTPConnection(host, timeout=5)
            c.request(method, path)
            assert c.getresponse().status in (404, 405)
            c.close()
        c = http.client.HTTPConnection(host, timeout=5)
        c.request("GET", "/")
        page = c.getresponse().read().decode("utf-8")
        assert "desktopApi()" in page and "open_memory" in page and "/api/open" not in page
    finally:
        httpd.shutdown()
        httpd.server_close()

"""Public-release plumbing: env-var names, default data home, legacy prefs migration, hook detection and the
icons shipped inside the wheel."""

import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import sys

import pytest

from cortel import config, desktop
from cortel.hooks import scan_transcript

ROOT = Path(__file__).resolve().parents[1]


def test_cortel_env_wins_and_legacy_names_still_work(monkeypatch, tmp_path):
    for name in ("VAULT", "DB", "HOME"):
        for prefix in ("CORTEL", "ENGRAM", "SECOND_BRAIN"):
            monkeypatch.delenv(f"{prefix}_{name}", raising=False)
    monkeypatch.setenv("SECOND_BRAIN_VAULT", str(tmp_path / "old"))
    assert config.Settings.from_env().vault_dir == (tmp_path / "old").resolve()
    monkeypatch.setenv("ENGRAM_VAULT", str(tmp_path / "engram"))
    monkeypatch.setenv("ENGRAM_DB", str(tmp_path / "engram.db"))
    s = config.Settings.from_env()
    assert s.vault_dir == (tmp_path / "engram").resolve() and s.db_path == (tmp_path / "engram.db").resolve()
    monkeypatch.setenv("CORTEL_VAULT", str(tmp_path / "new"))
    assert config.Settings.from_env().vault_dir == (tmp_path / "new").resolve()


def test_installed_package_keeps_data_out_of_site_packages(monkeypatch, tmp_path):
    assert config.is_source_checkout()  # the tests run from the repository
    assert not config.is_source_checkout(tmp_path)
    monkeypatch.setattr(config, "is_source_checkout", lambda root=None: False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    home = config.default_home()
    assert home in (tmp_path / "lad" / "Cortel", tmp_path / "xdg" / "cortel",
                    Path.home() / "Library" / "Application Support" / "Cortel")


@pytest.mark.skipif(sys.platform != "win32", reason="0.9 installs existed only on Windows")
def test_an_engram_install_keeps_its_data_until_a_cortel_folder_exists(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert config.user_data_dir() == tmp_path / "Cortel"
    (tmp_path / "Engram" / "vault").mkdir(parents=True)
    assert config.user_data_dir() == tmp_path / "Engram"
    (tmp_path / "Cortel").mkdir()
    assert config.user_data_dir() == tmp_path / "Cortel"


@pytest.mark.skipif(sys.platform != "win32", reason="the pre-Cortel desktop app was Windows-only")
@pytest.mark.parametrize("old", ["Engram", "SecondBrain"])
def test_legacy_desktop_prefs_are_copied_once_and_never_overwrite(monkeypatch, tmp_path, old):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    legacy = tmp_path / old / "desktop.json"
    legacy.parent.mkdir()
    legacy.write_text(json.dumps({"theme": "light"}), encoding="utf-8")
    dest = desktop.prefs_path()
    assert dest == tmp_path / "Cortel" / "desktop.json"
    assert desktop.migrate_legacy_prefs() is True
    assert desktop.load_theme(dest) == "light" and legacy.exists()
    desktop.save_theme(dest, "dark")
    assert desktop.migrate_legacy_prefs() is False and desktop.load_theme(dest) == "dark"


@pytest.mark.skipif(sys.platform != "win32", reason="the pre-Cortel desktop app was Windows-only")
def test_the_newest_legacy_prefs_win(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    for name, theme in (("Engram", "light"), ("SecondBrain", "dark")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "desktop.json").write_text(json.dumps({"theme": theme}), encoding="utf-8")
    assert desktop.migrate_legacy_prefs() is True
    assert desktop.load_theme(desktop.prefs_path()) == "light"


@pytest.mark.parametrize("platform, hint", [("darwin", "macOS"), ("linux", "cortel.desktop")])
def test_install_shortcut_explains_itself_off_windows(platform, hint):
    msg = desktop.shortcut_unsupported_message(platform)
    assert "cortel app" in msg and hint in msg


def test_app_identity():
    assert desktop.TITLE == "Cortel" and desktop.APP_ID == "Cortel.Desktop.App"
    assert desktop.ICON.is_file() and desktop.ICON.parent == config.ASSETS_DIR


@pytest.mark.parametrize("key", ["cortel", "second-brain", "memory"])
def test_hook_sees_saves_under_any_server_key(tmp_path, key):
    t = tmp_path / "t.jsonl"
    block = {"type": "tool_use", "name": f"mcp__{key}__write_memory"}
    t.write_text(json.dumps({"message": {"content": [block]}}) + "\n", encoding="utf-8")
    assert scan_transcript(t) == (1, False, True)


def test_wheel_ships_page_icons_and_entry_points(tmp_path):
    uv = shutil.which("uv")
    if not uv:
        pytest.skip("uv is not installed")
    out = subprocess.run([uv, "build", "--wheel", "-q", "-o", str(tmp_path), str(ROOT)],
                         capture_output=True, text=True)
    if out.returncode:
        pytest.skip(f"cannot build a wheel here: {out.stderr[-300:]}")
    wheel = next(tmp_path.glob("cortel-*.whl"))
    names = set(zipfile.ZipFile(wheel).namelist())
    assert {"cortel/ui.html", "cortel/assets/brain-mark.png", "cortel/assets/brain-mark.ico"} <= names
    meta = next(n for n in names if n.endswith("entry_points.txt"))
    entry = zipfile.ZipFile(wheel).read(meta).decode()
    assert "cortel = cortel.cli:main" in entry and "cortel-app = cortel.cli:app_main" in entry
    assert any(n.endswith("licenses/LICENSE") for n in names)

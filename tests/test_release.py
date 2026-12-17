"""Public-release plumbing: env-var names, default data home, legacy prefs migration, hook detection and the
icons shipped inside the wheel."""

import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from engram import config, desktop
from engram.hooks import scan_transcript

ROOT = Path(__file__).resolve().parents[1]


def test_engram_env_wins_and_legacy_names_still_work(monkeypatch, tmp_path):
    for name in ("VAULT", "DB", "HOME"):
        monkeypatch.delenv(f"ENGRAM_{name}", raising=False)
        monkeypatch.delenv(f"SECOND_BRAIN_{name}", raising=False)
    monkeypatch.setenv("SECOND_BRAIN_VAULT", str(tmp_path / "old"))
    assert config.Settings.from_env().vault_dir == (tmp_path / "old").resolve()
    monkeypatch.setenv("ENGRAM_VAULT", str(tmp_path / "new"))
    assert config.Settings.from_env().vault_dir == (tmp_path / "new").resolve()


def test_installed_package_keeps_data_out_of_site_packages(monkeypatch, tmp_path):
    assert config.is_source_checkout()  # the tests run from the repository
    assert not config.is_source_checkout(tmp_path)
    monkeypatch.setattr(config, "is_source_checkout", lambda root=None: False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    home = config.default_home()
    assert home in (tmp_path / "lad" / "Engram", tmp_path / "xdg" / "engram")


def test_legacy_desktop_prefs_are_copied_once_and_never_overwrite(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    legacy = tmp_path / "SecondBrain" / "desktop.json"
    legacy.parent.mkdir()
    legacy.write_text(json.dumps({"theme": "light"}), encoding="utf-8")
    dest = desktop.prefs_path()
    assert dest == tmp_path / "Engram" / "desktop.json"
    assert desktop.migrate_legacy_prefs() is True
    assert desktop.load_theme(dest) == "light" and legacy.exists()
    desktop.save_theme(dest, "dark")
    assert desktop.migrate_legacy_prefs() is False and desktop.load_theme(dest) == "dark"


def test_app_identity():
    assert desktop.TITLE == "Engram" and desktop.APP_ID == "Engram.Desktop.App"
    assert desktop.ICON.is_file() and desktop.ICON.parent == config.ASSETS_DIR


@pytest.mark.parametrize("key", ["engram", "second-brain", "memory"])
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
    wheel = next(tmp_path.glob("engram-*.whl"))
    names = set(zipfile.ZipFile(wheel).namelist())
    assert {"engram/ui.html", "engram/assets/brain-mark.png", "engram/assets/brain-mark.ico"} <= names
    meta = next(n for n in names if n.endswith("entry_points.txt"))
    entry = zipfile.ZipFile(wheel).read(meta).decode()
    assert "engram = engram.cli:main" in entry and "engram-app = engram.cli:app_main" in entry
    assert any(n.endswith("licenses/LICENSE") for n in names)

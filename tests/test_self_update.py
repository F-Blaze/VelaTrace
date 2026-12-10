"""One-click update: checksum, download failures, rollback and KiCad's PCM record. Temp folders only,
a fake downloader, no network; never the real KiCad folders."""
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
import zipfile

import pytest

from velatrace import self_update

REPO = Path(__file__).resolve().parent.parent
ZIP_URL = "https://github.com/F-Blaze/VelaTrace/releases/download/v0.2.0/VelaTrace-v0.2.0-pcm.zip"
SUMS_URL = "https://github.com/F-Blaze/VelaTrace/releases/download/v0.2.0/SHA256SUMS"
INFO = {"latest": "v0.2.0", "download_url": ZIP_URL, "checksums_url": SUMS_URL}
_SPEC = importlib.util.spec_from_file_location("launch_under_test", REPO / "launch.py")
launch = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(launch)


def package(version="0.2.0", identifier=self_update.IDENTIFIER):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("metadata.json", json.dumps({"identifier": identifier, "versions": [
            {"version": version, "status": "stable", "kicad_version": "10.0"}]}))
        archive.writestr("plugins/plugin.json", '{"new": true}')
        archive.writestr("plugins/launch.py", (REPO / "launch.py").read_text(encoding="utf-8") + "# new\n")
        archive.writestr("plugins/src/velatrace/__main__.py", "NEW = True\n")
        archive.writestr("plugins/new_only.txt", "new")
        archive.writestr("resources/icon.png", b"png")
    return data.getvalue()


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "3rdparty" / "plugins" / self_update.FOLDER
    (root / "src" / "velatrace").mkdir(parents=True)
    (root / "src" / "velatrace" / "__main__.py").write_text("OLD = True\n")
    (root / "plugin.json").write_text('{"old": true}')
    (root / "old_only.txt").write_text("old")
    shutil.copy(REPO / "launch.py", root / "launch.py")
    settings = tmp_path / "kicad-config" / "10.0"
    settings.mkdir(parents=True)
    monkeypatch.setenv("KICAD_CONFIG_HOME", str(settings.parent))
    (settings / "installed_packages.json").write_text(json.dumps({"packages": [{
        "package": {"identifier": self_update.IDENTIFIER, "versions": [{"version": "0.1.1"}]},
        "current_version": "0.1.1", "repository_id": "kicad-official", "repository_name": "KiCad official repository",
        "install_timestamp": 1, "pinned": False}]}))
    return SimpleNamespace(root=root, settings=settings, config=tmp_path / "velatrace-config")


def state(env):
    files = {p.relative_to(env.root).as_posix(): p.read_bytes() for p in env.root.rglob("*")
             if p.is_file() and "__pycache__" not in p.parts}
    return files, (env.settings / "installed_packages.json").read_bytes()


def web(zip_bytes, sums=None, errors=None):
    sums = sums if sums is not None else f"{hashlib.sha256(zip_bytes).hexdigest()}  VelaTrace-v0.2.0-pcm.zip\n".encode()
    files = {ZIP_URL: zip_bytes, SUMS_URL: sums}

    def download(url, limit, sink, deadline):
        if url in (errors or {}):
            raise errors[url]
        sink(files[url])
    return download


def run(env, download):
    return self_update.install(INFO, env.config, root=env.root, download=download)


def test_settings_folder_follows_kicad_config_home(env):
    assert self_update.kicad_settings_dir() == env.settings


def test_update_replaces_the_files_and_keeps_the_pcm_record_valid(env):
    assert run(env, web(package())) == "0.2.0"
    assert (env.root / "src" / "velatrace" / "__main__.py").read_text() == "NEW = True\n"
    assert (env.root / "new_only.txt").is_file() and not (env.root / "old_only.txt").exists()
    assert (env.root / "launch.py").read_text(encoding="utf-8").endswith("# new\n")
    assert not (env.root / self_update.JOURNAL).exists()
    (entry,) = json.loads((env.settings / "installed_packages.json").read_text())["packages"]
    assert entry["current_version"] == "0.2.0" and entry["repository_id"] == "kicad-official"
    assert [v["version"] for v in entry["package"]["versions"]] == ["0.1.1", "0.2.0"]
    assert (env.config / "update" / "old" / "old_only.txt").read_text() == "old"   # the backup stays


def test_checksum_mismatch_changes_nothing(env):
    before = state(env)
    with pytest.raises(self_update.UpdateError, match="checksum"):
        run(env, web(package(), sums=b"0" * 64 + b"  VelaTrace-v0.2.0-pcm.zip\n"))
    assert state(env) == before


def test_release_checksum_file_without_the_zip_is_refused(env):
    before = state(env)
    with pytest.raises(self_update.UpdateError, match="doesn't list"):
        run(env, web(package(), sums=b"abc  other.zip\n"))
    assert state(env) == before


@pytest.mark.parametrize("error", [self_update.UpdateError("The download was cut short."),
                                   self_update.Offline("Couldn't reach github.com.")])
def test_failed_or_offline_download_changes_nothing(env, error):
    before = state(env)
    with pytest.raises(type(error)):
        run(env, web(package(), errors={ZIP_URL: error}))
    assert state(env) == before


def test_a_foreign_package_is_refused(env):
    zip_bytes = package(identifier="com.example.other")
    before = state(env)
    with pytest.raises(self_update.UpdateError, match="not a VelaTrace package"):
        run(env, web(zip_bytes))
    assert state(env) == before


def test_error_while_installing_rolls_back_files_and_record(env, monkeypatch):
    before = state(env)

    def broken_write(path, data):
        raise OSError("disk full")
    monkeypatch.setattr(self_update, "_atomic_write", broken_write)
    with pytest.raises(self_update.UpdateError, match="undone"):
        run(env, web(package()))
    assert state(env) == before
    assert not (env.root / self_update.JOURNAL).exists()


@pytest.mark.parametrize("dies_in", ["out", "in"])
def test_launch_undoes_an_update_that_died_halfway(env, monkeypatch, dies_in):
    """The process is killed mid-swap (no in-process undo): the next start puts everything back."""
    before = state(env)
    real_move = shutil.move

    def move(source, target):
        moving_new = "update" in Path(source).parts and "new" in Path(source).parts
        if Path(source).name == "src" and moving_new == (dies_in == "in"):
            raise KeyboardInterrupt   # stands in for the process dying here
        return real_move(source, target)
    monkeypatch.setattr(self_update.shutil, "move", move)
    monkeypatch.setattr(self_update, "_undo_function", lambda root: lambda _: None)
    with pytest.raises(KeyboardInterrupt):
        run(env, web(package()))
    assert (env.root / self_update.JOURNAL).exists() and state(env) != before
    monkeypatch.setattr(self_update.shutil, "move", real_move)
    launch.undo_interrupted_update(env.root)
    assert state(env) == before
    assert not (env.root / self_update.JOURNAL).exists()


def test_one_click_is_refused_where_it_cannot_be_done_cleanly(env):
    assert self_update.eligible(INFO, env.root) is None
    assert "checksum" in self_update.eligible(dict(INFO, checksums_url=None), env.root)
    assert "Plugin and Content Manager" in self_update.eligible(INFO, env.root.parent)
    (env.root / ".git").mkdir()
    assert "git" in self_update.eligible(INFO, env.root)
    (env.root / ".git").rmdir()
    record = env.settings / "installed_packages.json"
    data = json.loads(record.read_text())
    data["packages"][0]["pinned"] = True
    record.write_text(json.dumps(data))
    assert "pinned" in self_update.eligible(INFO, env.root)
    record.write_text('{"packages": []}')
    assert "doesn't include VelaTrace" in self_update.eligible(INFO, env.root)
    assert self_update.eligible(INFO) is not None   # this source checkout itself


@pytest.mark.parametrize("url", ["http://github.com/F-Blaze/VelaTrace/releases/download/v1/x-pcm.zip",
                                 "https://github.com/someone/else/releases/download/v1/x-pcm.zip",
                                 "https://evil.example/F-Blaze/VelaTrace/releases/download/v1/x-pcm.zip",
                                 "https://github.com:8443/F-Blaze/VelaTrace/releases/download/v1/x-pcm.zip"])
def test_downloads_only_from_our_releases(url):
    with pytest.raises(self_update.UpdateError, match="Refused"):
        self_update._download(url, 10, lambda _: None, 0)

"""One-click Update: download the release's PCM zip, check its SHA-256, swap the plugin files.

Runs only when the user clicks Update and confirms; never in the background. It installs the way
KiCad's Plugin and Content Manager (PCM) does: same folder (3rdparty/plugins/<identifier with _>)
and the same entry in KiCad's installed_packages.json, so KiCad shows the new version and later PCM
updates keep working. KiCad installs requirements.txt itself at its next start, so new Python
packages need nothing here. Downloads and unpacking only write to <config>/update; the swap is
journaled and undone on any error (launch.py undoes it if the process died mid-swap).
Blocking: call from a worker thread.
"""
from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import ssl
import sys
import time
from time import monotonic
import zipfile
from urllib.parse import urljoin, urlsplit

from .network import connect_before
from .parts_db import _atomic_write

IDENTIFIER = "com.github.f-blaze.velatrace"
FOLDER = IDENTIFIER.replace(".", "_")   # PCM's folder name for the package
RELEASES = "https://github.com/F-Blaze/VelaTrace/releases/download/"
ASSET_HOSTS = frozenset({"objects.githubusercontent.com", "release-assets.githubusercontent.com"})
USER_AGENT = "VelaTrace-update (+https://github.com/F-Blaze/VelaTrace)"
TIMEOUT = 120.0
ZIP_LIMIT, SUMS_LIMIT, UNPACKED_LIMIT = 50_000_000, 65_536, 200_000_000
JOURNAL = ".velatrace-update.json"   # launch.py reads the same name
RECORD = "installed_packages.json"


class UpdateError(Exception):
    """The update did not happen; the installed plugin is unchanged."""


class Offline(UpdateError):
    """No connection: nothing was downloaded or changed."""


def plugin_root() -> Path:
    return Path(__file__).resolve().parents[2]


def kicad_settings_dir() -> Path:
    """KiCad 10's user settings folder, as its PATHS::CalculateUserSettingsPath works it out."""
    if os.environ.get("KICAD_CONFIG_HOME"):
        base = Path(os.environ["KICAD_CONFIG_HOME"])
    elif sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / "kicad"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Preferences" / "kicad"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "kicad"
    return base / "10.0"


def _entry(data) -> dict:
    return next(p for p in data["packages"] if p["package"]["identifier"] == IDENTIFIER)


def eligible(info, root=None, settings=None) -> str | None:
    """None when one click can update this copy; otherwise why not (the manual way still works)."""
    root, settings = Path(root or plugin_root()), Path(settings or kicad_settings_dir())
    url, sums = str((info or {}).get("download_url") or ""), str((info or {}).get("checksums_url") or "")
    if not (url.startswith(RELEASES) and url.endswith("-pcm.zip") and sums.startswith(RELEASES)):
        return "This release has no package with a checksum file, so it can't be installed with one click."
    if (root / ".git").exists():
        return "This copy of VelaTrace is a git checkout; update it with git."
    if root.name != FOLDER or root.parent.name != "plugins":
        return "This copy of VelaTrace wasn't installed by KiCad's Plugin and Content Manager."
    try:
        entry = _entry(json.loads((settings / RECORD).read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError, StopIteration):
        return "KiCad's list of installed packages doesn't include VelaTrace."
    if entry.get("pinned"):
        return "VelaTrace is pinned in KiCad's Plugin and Content Manager."
    return None


def _download(url: str, limit: int, sink, deadline: float) -> None:
    """GET over verified TLS from our release URLs only, following at most two redirects to GitHub's
    asset hosts. No cookies. Offline when the connection fails before any answer."""
    for _ in range(3):
        parts = urlsplit(url)
        allowed = url.startswith(RELEASES) if parts.hostname == "github.com" else parts.hostname in ASSET_HOSTS
        if parts.scheme != "https" or parts.port or parts.username or not allowed:
            raise UpdateError(f"Refused to download from {parts.hostname or url}.")
        connection = http.client.HTTPSConnection(parts.hostname, 443, timeout=TIMEOUT,
                                                 context=ssl.create_default_context())
        connection._create_connection = lambda address, timeout, source_address=None: connect_before(
            address, deadline, source_address)
        try:
            try:
                connection.request("GET", parts.path + ("?" + parts.query if parts.query else ""),
                                   headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"})
                response = connection.getresponse()
            except ssl.SSLError as exc:
                raise UpdateError(f"Secure connection to {parts.hostname} failed.") from exc
            except OSError as exc:   # DNS, refused, no route, timed out: nothing arrived
                raise Offline(f"Couldn't reach {parts.hostname}.") from exc
            if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                url = urljoin(url, response.getheader("Location"))
                continue
            if response.status != 200:
                raise UpdateError(f"{parts.hostname} answered HTTP {response.status}.")
            received = 0
            while chunk := _read(connection, response, deadline):
                received += len(chunk)
                if received > limit:
                    raise UpdateError("The download is larger than expected.")
                sink(chunk)
            declared = response.getheader("Content-Length")
            if declared and declared.isdigit() and int(declared) != received:
                raise UpdateError("The download was cut short.")
            return
        except (OSError, http.client.HTTPException) as exc:
            raise UpdateError(f"The download from {parts.hostname} failed ({exc or type(exc).__name__}).") from exc
        finally:
            connection.close()
    raise UpdateError("Too many redirects.")


def _read(connection, response, deadline) -> bytes:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise UpdateError("The download timed out.")
    if connection.sock:
        connection.sock.settimeout(remaining)
    return response.read(262144)


def _expected_sha(sums: bytes, name: str) -> str:
    for line in sums.decode("utf-8", "replace").splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[1].lstrip("*") == name and re.fullmatch(r"[0-9a-fA-F]{64}", fields[0]):
            return fields[0].lower()
    raise UpdateError(f"The release's checksum file doesn't list {name}, so it was not installed.")


def _unpack(package: Path, new: Path) -> dict:
    """The zip's plugins/ part into `new`; returns its single PCM version entry."""
    try:
        with zipfile.ZipFile(package) as archive:
            meta = json.loads(archive.read("metadata.json"))
            versions = meta.get("versions") if isinstance(meta, dict) else None
            if (meta.get("identifier") != IDENTIFIER or not isinstance(versions, list) or len(versions) != 1
                    or not isinstance(versions[0], dict) or not versions[0].get("version")):
                raise UpdateError("The package is not a VelaTrace package.")
            total = 0
            for item in archive.infolist():
                path = PurePosixPath(item.filename)
                if path.parts[:1] != ("plugins",) or item.is_dir():
                    continue
                rel = path.parts[1:]
                if not rel or ".." in rel or "\\" in item.filename or ":" in item.filename:
                    raise UpdateError("The package contains an unsafe file name.")
                total += item.file_size
                if total > UNPACKED_LIMIT:
                    raise UpdateError("The package is larger than expected.")
                target = new.joinpath(*rel)
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(item) as source, open(target, "wb") as out:   # reads stop at file_size
                    shutil.copyfileobj(source, out)
    except (zipfile.BadZipFile, KeyError, ValueError) as exc:
        raise UpdateError(f"The package is damaged ({exc}).") from exc
    for needed in ("plugin.json", "launch.py", "src/velatrace/__main__.py"):
        if not (new / needed).is_file():
            raise UpdateError(f"The package has no {needed}.")
    return versions[0]


def _undo_function(root: Path):
    """launch.py's undo_interrupted_update: one implementation for both a failed swap and a crash."""
    spec = importlib.util.spec_from_file_location("velatrace_launch", root / "launch.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.undo_interrupted_update


def _apply(root: Path, new: Path, old: Path, record: Path, version: dict) -> None:
    undo = _undo_function(root)
    original = record.read_bytes()
    data = json.loads(original)
    entry = _entry(data)
    old.mkdir()
    (old.parent / RECORD).write_bytes(original)
    journal = root / JOURNAL

    def phase(name):
        journal.write_text(json.dumps({"backup": str(old), "record": str(record),
                                       "record_backup": str(old.parent / RECORD), "phase": name}), encoding="utf-8")
    try:
        phase("out")
        for item in list(root.iterdir()):
            if item.name == "launch.py":
                shutil.copy2(item, old / item.name)   # stays in place until the very end
            elif item.name != JOURNAL:
                shutil.move(item, old / item.name)
        phase("in")
        for item in sorted(new.iterdir(), key=lambda p: p.name == "launch.py"):
            if item.name == "launch.py":   # replaced in one step: a launch.py is always there
                shutil.copy2(item, root / "launch.py.new")
                os.replace(root / "launch.py.new", root / "launch.py")
            else:
                shutil.move(item, root / item.name)
        versions = entry["package"].setdefault("versions", [])
        if not any(isinstance(v, dict) and v.get("version") == version["version"] for v in versions):
            versions.append(version)   # PCM looks the current version up in this list
        entry.update(current_version=version["version"], install_timestamp=int(time.time()))
        _atomic_write(record, (json.dumps(data, indent=4) + "\n").encode("utf-8"))
        journal.unlink()
    except BaseException:
        undo(root)
        raise


def install(info, config_dir, *, root=None, settings=None, progress=lambda text: None,
            download=_download) -> str:
    """Download, verify and install the release in `info` (check_for_updates' result). Returns the
    installed PCM version. Raises Offline or UpdateError; then the plugin and KiCad's record are as before."""
    root, settings = Path(root or plugin_root()), Path(settings or kicad_settings_dir())
    reason = eligible(info, root, settings)
    if reason:
        raise UpdateError(reason)
    work = Path(config_dir) / "update"   # the previous update's backup goes now
    shutil.rmtree(work, ignore_errors=True)
    (work / "new").mkdir(parents=True)
    deadline = monotonic() + TIMEOUT
    url = info["download_url"]
    name = url.rsplit("/", 1)[1]
    progress("Downloading…")
    sums = bytearray()
    download(info["checksums_url"], SUMS_LIMIT, sums.extend, deadline)
    expected = _expected_sha(bytes(sums), name)
    digest, package = hashlib.sha256(), work / name
    with open(package, "wb") as out:
        download(url, ZIP_LIMIT, lambda chunk: (digest.update(chunk), out.write(chunk)), deadline)
    if digest.hexdigest() != expected:
        raise UpdateError("The download doesn't match the release's SHA-256 checksum, so it was not installed.")
    progress("Checking the package…")
    version = _unpack(package, work / "new")
    progress("Installing…")
    try:
        _apply(root, work / "new", work / "old", settings / RECORD, version)
    except UpdateError:
        raise
    except Exception as exc:
        raise UpdateError(f"Installing failed and was undone ({exc or type(exc).__name__}).") from exc
    return version["version"]

"""Self-update from the project's GitHub releases.

Every hour (and shortly after start) the installed app asks GitHub for the latest
release. If it is newer, the Setup .exe is downloaded to the app's data folder,
checked against the SHA-256 digest GitHub publishes for it, and run silently;
the installer closes the app, replaces it and starts it again. Settings and
history are untouched. Only runs in the installed (frozen) build.
"""

from __future__ import annotations

import hashlib
import logging
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import requests

from app.version import __version__

log = logging.getLogger(__name__)

REPO = "TheSkiv/WoW_AH_Scanner"
LATEST_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
ASSET_RE = re.compile(r"^WoW-AH-Scanner-Setup-(\d+\.\d+\.\d+)\.exe$")
ALLOWED_HOSTS = ("github.com", "api.github.com", "objects.githubusercontent.com",
                 "release-assets.githubusercontent.com")
INSTALL_ARGS = ["/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS"]


def parse_version(v: str) -> tuple[int, int, int] | None:
    m = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", v.strip())
    return tuple(int(x) for x in m.groups()) if m else None


def is_newer(candidate: str, current: str) -> bool:
    c, cur = parse_version(candidate), parse_version(current)
    return c is not None and cur is not None and c > cur


def updates_enabled() -> bool:
    return bool(getattr(sys, "frozen", False)) and parse_version(__version__) is not None


def _host_ok(url: str) -> bool:
    p = urlparse(url)
    return p.scheme == "https" and p.hostname in ALLOWED_HOSTS


@dataclass(frozen=True)
class Update:
    version: str
    url: str
    size: int
    sha256: str | None
    notes: str


class UpdateError(Exception):
    pass


def check(session: requests.Session | None = None, current: str = __version__) -> Update | None:
    """Latest release if newer than `current`, else None."""
    s = session or requests.Session()
    r = s.get(LATEST_URL, headers={"Accept": "application/vnd.github+json",
                                   "User-Agent": "WoW_AH_Scanner-updater"}, timeout=(5, 20))
    if r.status_code == 404:
        return None  # no release yet, or repository not reachable without login
    if r.status_code != 200:
        raise UpdateError(f"GitHub answered HTTP {r.status_code}")
    rel = r.json()
    tag = str(rel.get("tag_name", ""))
    if rel.get("draft") or rel.get("prerelease") or not is_newer(tag, current):
        return None
    for a in rel.get("assets") or []:
        m = ASSET_RE.match(str(a.get("name", "")))
        if not m or parse_version(m.group(1)) != parse_version(tag):
            continue
        url = str(a.get("browser_download_url", ""))
        if not _host_ok(url):
            raise UpdateError("unexpected download host")
        digest = str(a.get("digest") or "")
        sha = digest.split(":", 1)[1].lower() if digest.lower().startswith("sha256:") else None
        return Update(m.group(1), url, int(a.get("size") or 0), sha, str(rel.get("body") or "")[:500])
    return None  # release exists but its installer is not attached yet


def download(update: Update, folder: Path, session: requests.Session | None = None) -> Path:
    s = session or requests.Session()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"WoW-AH-Scanner-Setup-{update.version}.exe"
    part = target.with_suffix(".part")
    h = hashlib.sha256()
    size = 0
    with s.get(update.url, stream=True, timeout=(5, 60), headers={"User-Agent": "WoW_AH_Scanner-updater"}) as r:
        if not _host_ok(r.url):
            raise UpdateError("download was redirected to an unexpected host")
        if r.status_code != 200:
            raise UpdateError(f"download failed: HTTP {r.status_code}")
        with part.open("wb") as f:
            for chunk in r.iter_content(1 << 16):
                f.write(chunk)
                h.update(chunk)
                size += len(chunk)
    if update.size and size != update.size:
        part.unlink(missing_ok=True)
        raise UpdateError(f"download incomplete ({size} of {update.size} bytes)")
    if update.sha256 and h.hexdigest() != update.sha256:
        part.unlink(missing_ok=True)
        raise UpdateError("download failed its integrity check")
    part.replace(target)
    return target


def launch_installer(installer: Path) -> None:
    """Start the silent install; the installer closes this app and restarts it."""
    flags = 0x00000008 | 0x00000200 if sys.platform == "win32" else 0  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    subprocess.Popen([str(installer), *INSTALL_ARGS], close_fds=True, creationflags=flags)


def cleanup(folder: Path) -> None:
    """Remove installers left from earlier updates."""
    if folder.is_dir():
        for f in folder.glob("WoW-AH-Scanner-Setup-*"):
            try:
                f.unlink()
            except OSError:
                pass

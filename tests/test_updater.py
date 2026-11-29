"""Self-updater: release detection, download integrity, safety."""

import hashlib

import pytest

from app.services import updater
from app.services.updater import Update, UpdateError, check, download, is_newer

PAYLOAD = b"MZ fake installer bytes" * 100


class Resp:
    def __init__(self, status=200, json=None, content=b"", url="https://release-assets.githubusercontent.com/x"):
        self.status_code, self._json, self.content, self.url = status, json, content, url

    def json(self):
        return self._json

    def iter_content(self, n):
        for i in range(0, len(self.content), n):
            yield self.content[i:i + n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Session:
    def __init__(self, resp):
        self.resp = resp
        self.urls = []

    def get(self, url, **kw):
        self.urls.append(url)
        return self.resp


def release(tag="v1.2.0", name=None, url=None, digest=None, draft=False):
    name = name or f"WoW-AH-Scanner-Setup-{tag.lstrip('v')}.exe"
    return {"tag_name": tag, "draft": draft, "prerelease": False, "body": "notes", "assets": [{
        "name": name, "size": len(PAYLOAD),
        "browser_download_url": url or f"https://github.com/TheSkiv/WoW_AH_Scanner/releases/download/{tag}/{name}",
        "digest": digest if digest is not None else "sha256:" + hashlib.sha256(PAYLOAD).hexdigest()}]}


def test_version_compare():
    assert is_newer("v1.2.0", "1.1.0") and is_newer("1.10.0", "1.9.9")
    assert not is_newer("v1.1.0", "1.1.0") and not is_newer("v1.0.9", "1.1.0")
    assert not is_newer("v1.2.0", "0.0.0-dev")  # source runs never update


def test_check_finds_newer_release():
    u = check(Session(Resp(json=release())), current="1.1.0")
    assert u.version == "1.2.0" and u.sha256 == hashlib.sha256(PAYLOAD).hexdigest()


@pytest.mark.parametrize("rel,current", [
    (release(), "1.2.0"),                                   # already up to date
    (release(draft=True), "1.1.0"),                         # drafts ignored
    (release(name="Something-else.exe"), "1.1.0"),          # installer not attached yet
    (release(name="WoW-AH-Scanner-Setup-1.1.5.exe"), "1.1.0"),  # asset version must match tag
])
def test_check_returns_none(rel, current):
    assert check(Session(Resp(json=rel)), current=current) is None


def test_check_404_means_no_update():
    assert check(Session(Resp(status=404, json={})), current="1.0.0") is None


def test_check_refuses_foreign_download_host():
    with pytest.raises(UpdateError):
        check(Session(Resp(json=release(url="https://evil.example/setup.exe"))), current="1.0.0")


def upd(sha=None, size=len(PAYLOAD)):
    return Update("1.2.0", "https://github.com/x/setup.exe", size,
                  sha if sha is not None else hashlib.sha256(PAYLOAD).hexdigest(), "")


def test_download_verifies_digest(tmp_path):
    path = download(upd(), tmp_path, Session(Resp(content=PAYLOAD)))
    assert path.read_bytes() == PAYLOAD and path.name == "WoW-AH-Scanner-Setup-1.2.0.exe"


def test_download_rejects_tampered_file(tmp_path):
    with pytest.raises(UpdateError):
        download(upd(sha="0" * 64), tmp_path, Session(Resp(content=PAYLOAD)))
    assert not list(tmp_path.iterdir())  # nothing left to run


def test_download_rejects_truncated_file(tmp_path):
    with pytest.raises(UpdateError):
        download(upd(), tmp_path, Session(Resp(content=PAYLOAD[:-10])))


def test_download_rejects_redirect_to_other_host(tmp_path):
    with pytest.raises(UpdateError):
        download(upd(), tmp_path, Session(Resp(content=PAYLOAD, url="https://evil.example/x")))


def test_disabled_when_running_from_source():
    assert not updater.updates_enabled()

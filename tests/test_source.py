import hashlib
from io import BytesIO
from urllib.error import HTTPError

import pytest

from retail_forecast import source


class Response(BytesIO):
    def __init__(self, body, status=200, headers=None):
        super().__init__(body)
        self.status = status
        self.headers = headers or {}


class Opener:
    def __init__(self, payload, disallow=False, rate=None):
        self.payload = payload
        self.disallow = disallow
        self.rate = rate
        self.requests = []

    def open(self, target, timeout):
        self.requests.append(target)
        if target == source.ROBOTS_URL:
            if self.disallow:
                return Response(b"User-agent: *\nDisallow: /static/\n")
            if self.rate is not None:
                return Response(f"User-agent: *\nCrawl-delay: {self.rate}\n".encode())
            raise HTTPError(target, 404, "Missing robots policy", {}, None)
        header = target.get_header("Range")
        if header:
            start = int(header.removeprefix("bytes=").rstrip("-"))
            size = len(self.payload)
            return Response(self.payload[start:], 206, {"Content-Range": f"bytes {start}-{size - 1}/{size}"})
        return Response(self.payload)


def configure(monkeypatch, payload, opener):
    monkeypatch.setattr(source, "SOURCE_BYTES", len(payload))
    monkeypatch.setattr(source, "SOURCE_SHA256", hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(source.request, "build_opener", lambda *_: opener)
    delays = []
    monkeypatch.setattr(source.time, "sleep", delays.append)
    return delays


def test_download_resumes_and_reuses_verified_archive(tmp_path, monkeypatch):
    payload = b"public archive"
    opener = Opener(payload)
    delays = configure(monkeypatch, payload, opener)
    (tmp_path / "online-retail-ii.part").write_bytes(payload[:4])
    archive = source.get_archive(tmp_path)
    assert archive.read_bytes() == payload
    assert opener.requests[1].get_header("Range") == "bytes=4-"
    assert delays == [0.6]
    assert source.get_archive(tmp_path) == archive
    assert len(opener.requests) == 2


def test_disallowed_source_is_never_downloaded(tmp_path, monkeypatch):
    payload = b"public archive"
    opener = Opener(payload, disallow=True)
    configure(monkeypatch, payload, opener)
    with pytest.raises(ValueError, match="robots policy"):
        source.get_archive(tmp_path)
    assert opener.requests == [source.ROBOTS_URL]


def test_partial_response_is_preserved_for_retry(tmp_path, monkeypatch):
    payload = b"public archive"
    opener = Opener(payload[:4], rate=2)
    delays = configure(monkeypatch, payload, opener)
    with pytest.raises(ValueError, match="ended early"):
        source.get_archive(tmp_path)
    assert delays == [2]
    assert (tmp_path / "online-retail-ii.part").read_bytes() == payload[:4]

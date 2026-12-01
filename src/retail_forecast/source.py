"""Fetch and verify the public UCI release without exposing transaction records."""

import hashlib
import os
from pathlib import Path
import re
import time
from urllib import error, request, robotparser
from zipfile import ZipFile

SOURCE_URL = "https://archive.ics.uci.edu/static/public/502/online%2Bretail%2Bii.zip"
ROBOTS_URL = "https://archive.ics.uci.edu/robots.txt"
SOURCE_SHA256 = "572e36277c2390fbfde10664750731e0a86f55e33470d91919085f0408e67bfb"
USER_AGENT = "RetailForecast/0.1 (downloads the public UCI dataset)"
WORKBOOK = "online_retail_II.xlsx"
MAX_BYTES = 55 * 1024 * 1024
SOURCE_BYTES = 45_622_418
CHUNK_SIZE = 256 * 1024


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _robots_delay(opener) -> float:
    policy = robotparser.RobotFileParser(ROBOTS_URL)
    try:
        with opener.open(ROBOTS_URL, timeout=30) as response:
            policy.parse(response.read(1_000_000).decode("utf-8", errors="replace").splitlines())
    except error.HTTPError as exc:
        if exc.code not in {404, 410}:
            raise
        return 0.6
    if not policy.can_fetch(USER_AGENT, SOURCE_URL):
        raise ValueError("UCI robots policy disallows the dataset download.")
    rate = policy.request_rate(USER_AGENT)
    return max(0.6, policy.crawl_delay(USER_AGENT) or 0, rate.seconds / rate.requests if rate else 0)


def _complete_download(opener, partial: Path) -> None:
    size = partial.stat().st_size if partial.exists() else 0
    download = request.Request(SOURCE_URL, headers={"Range": f"bytes={size}-"} if size else {})
    with opener.open(download, timeout=45) as response:
        if response.status == 206:
            content_range = response.headers.get("Content-Range", "")
            match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", content_range)
            if not match or int(match[1]) != size or int(match[3]) > MAX_BYTES:
                raise ValueError("UCI returned an unexpected byte range.")
            mode = "ab"
        else:
            mode = "wb"
            size = 0
        with partial.open(mode) as destination:
            for chunk in iter(lambda: response.read(CHUNK_SIZE), b""):
                size += len(chunk)
                if size > MAX_BYTES:
                    raise ValueError("UCI download exceeded its expected size limit.")
                destination.write(chunk)
    if size < SOURCE_BYTES:
        raise ValueError("UCI download ended early. Retry the command to resume from the cached portion.")


def get_archive(cache: Path) -> Path:
    """Reuse verified local bytes. Interrupted downloads can resume on the next run."""
    from filelock import FileLock

    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / "online-retail-ii.zip"
    partial = cache / "online-retail-ii.part"
    with FileLock(str(cache / "online-retail-ii.lock"), timeout=240):
        if archive.exists() and sha256_file(archive) == SOURCE_SHA256:
            return archive
        if partial.exists() and sha256_file(partial) == SOURCE_SHA256:
            os.replace(partial, archive)
            return archive
        opener = request.build_opener(_NoRedirect)
        opener.addheaders = [("User-Agent", USER_AGENT), ("Accept-Encoding", "identity")]
        delay = _robots_delay(opener)
        time.sleep(delay)
        try:
            _complete_download(opener, partial)
        except error.HTTPError as exc:
            if exc.code != 416 or not partial.exists():
                raise
            partial.unlink()
            time.sleep(delay)
            _complete_download(opener, partial)
        if sha256_file(partial) != SOURCE_SHA256:
            partial.unlink()
            raise ValueError("UCI archive checksum mismatch. Verify the source before updating its checksum.")
        os.replace(partial, archive)
    return archive


def extract_workbook(archive: Path, directory: Path) -> Path:
    """Read only the named workbook into a private run directory."""
    from shutil import copyfileobj

    path = directory / WORKBOOK
    with ZipFile(archive) as release, release.open(WORKBOOK) as source, path.open("wb") as dest:
        copyfileobj(source, dest, CHUNK_SIZE)
    return path

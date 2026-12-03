"""Check release files and reachable Git history for language and privacy findings."""

import argparse
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

from pypdf import PdfReader


EMAIL = re.compile(r"(?i)[A-Z0-9.!#$%&'*+\-/=?^_`{|}~]+@[A-Z0-9.-]+\.[A-Z]{2,}")
UNIX_PATH = r"/(?:users|home|volumes)/|/(?:private/)?var/folders/"
LOCAL_PATH = re.compile(UNIX_PATH + r"|(?<![A-Z0-9])[A-Z]:[\\/]+(?=[^\s\\/])", re.IGNORECASE)
RAW_LOCAL_PATH = re.compile(
    UNIX_PATH + r"|(?<![A-Z0-9])[A-Z]:[\\/][A-Z0-9_. -]{2,}[\\/](?=[A-Z0-9_. -]{2})",
    re.IGNORECASE,
)
# The shared system font directory is public and is listed by the portfolio cover script.
SYSTEM_FONT_DIR = re.compile(r"(?<![A-Z0-9])[A-Z]:[\\/]+Windows[\\/]+Fonts\b", re.IGNORECASE)
CREDENTIAL = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|"
    r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,}|"
    r"(?:AKIA|ASIA)[A-Z0-9]{16}|xox[baprs]-[A-Za-z0-9-]{15,}|"
    r"sk-(?:proj-|svcacct-|ant-)?[A-Za-z0-9_-]{25,}|AIza[A-Za-z0-9_-]{35}|"
    r"(?:npm_|hf_)[A-Za-z0-9]{30,}|pypi-[A-Za-z0-9_-]{40,}|"
    r"eyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{12,})\b|"
    r"(?i:"
    r"\b(?:api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret|secret[_-]?key)"
    r"\s*[:=]\s*['\"][A-Za-z0-9_./+=-]{24,}['\"])"
)
CJK_TERMS = ("CJK", "HIRAGANA", "KATAKANA", "HANGUL", "BOPOMOFO", "IDEOGRAPH")
PUBLIC_EMAILS = {"noreply" + "@example.com", ("236154802+ByronLi0207" + "@" + "users.noreply.github.com").casefold()}
CATEGORIES = ("CJK characters", "local paths", "email addresses", "private terms", "credential patterns", "unreadable records")
DASHBOARD_DATA = re.compile(
    r"(<script\b[^>]*\s+id\s*=\s*(?:\"run-data\"|'run-data')[^>]*>)(.*?)(</script\s*>)",
    flags=re.IGNORECASE | re.DOTALL,
)


def git(*args, input_bytes=None):
    result = subprocess.run(["git", *args], input=input_bytes, capture_output=True, check=True)
    return result.stdout


def json_strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, member in value.items():
            yield key
            yield from json_strings(member)
    elif isinstance(value, list):
        for member in value:
            yield from json_strings(member)


def decode_dashboard_text(document):
    def replace(match):
        opening, fragment, closing = match.groups()
        if fragment.strip() in {"$payload", "${payload}"}:
            return match.group()
        decoded = "\n".join(json_strings(json.loads(fragment)))
        return f"{opening}\n{decoded}\n{closing}"

    return DASHBOARD_DATA.sub(replace, document)


def extract_text(content):
    if content.startswith(b"%PDF-"):
        reader = PdfReader(BytesIO(content))
        text = [page.extract_text() or "" for page in reader.pages]
        text.extend(str(value) for value in (reader.metadata or {}).values())
    elif content.startswith(b"\x89PNG\r\n\x1a\n"):
        from PIL import Image

        with Image.open(BytesIO(content)) as image:
            text = [value for value in image.info.values() if isinstance(value, str)]
    elif b"\x00" not in content:
        return decode_dashboard_text(content.decode("utf-8", errors="replace")), ""
    else:
        text = []
    # Also check recognizable plaintext patterns in binary objects.
    return "\n".join(text), content.decode("ascii", errors="replace")


def history_records():
    head = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], capture_output=True)
    refs = ("HEAD",) if head.returncode == 0 else ()
    ids = sorted(set(git("rev-list", "--objects", "--no-object-names", "--all", *refs).splitlines()))
    if not ids:
        return
    objects = git("cat-file", "--batch-check=%(objecttype) %(objectname)", input_bytes=b"\n".join(ids) + b"\n")
    for line in objects.decode("ascii").splitlines():
        kind, oid = line.split()
        if kind == "tree":
            # Read names from every reachable tree, including historical renames.
            payload = git("ls-tree", "--name-only", "-z", oid).replace(b"\0", b"\n")
        else:
            payload = git("cat-file", kind, oid)
        yield f"history {kind} {oid}", "", payload


def worktree_records(include_output):
    paths = set(Path(os.fsdecode(name)) for name in git("ls-files", "-co", "--exclude-standard", "-z").split(b"\0") if name)
    generated = set()
    root = None
    if include_output:
        root = include_output.resolve()
        generated.update(
            path for path in include_output.iterdir()
            if path.is_file() and path.suffix in {".csv", ".json", ".html", ".pdf"}
        )
    for index, path in enumerate(sorted(paths | generated), start=1):
        label = f"worktree entry {index}"
        name = path.name if path.is_absolute() else str(path)
        try:
            if path.is_symlink():
                target = os.readlink(path)
                resolved = path.resolve()
                if path in generated and resolved.is_relative_to(root):
                    yield label, name, resolved.read_bytes()
                else:
                    yield label, name, os.fsencode(target)
            elif path.is_file():
                yield label, name, path.read_bytes()
        except OSError:
            yield label, name, None


def audit(records, private_terms):
    totals = dict.fromkeys(CATEGORIES, 0)
    count = 0
    for label, path, content in records:
        count += 1
        try:
            parsed, raw = extract_text(content)
            text = f"{path}\n{parsed}"
        except Exception:
            # Binary parsers may echo file contents in errors. Only report the record ID.
            totals["unreadable records"] += 1
            print(f"{label}: unreadable record", file=sys.stderr)
            continue
        searchable = f"{text}\n{raw}"
        folded = searchable.casefold()
        checks = {
            "CJK characters": sum(
                any(term in unicodedata.name(character, "") for term in CJK_TERMS)
                for character in text if not character.isascii()
            ),
            "local paths": len(LOCAL_PATH.findall(SYSTEM_FONT_DIR.sub("", text)))
            + len(RAW_LOCAL_PATH.findall(SYSTEM_FONT_DIR.sub("", raw))),
            "email addresses": sum(match.group(0).casefold() not in PUBLIC_EMAILS for match in EMAIL.finditer(text)),
            "private terms": sum(folded.count(term) for term in private_terms),
            "credential patterns": len(CREDENTIAL.findall(searchable)),
        }
        for category, total in checks.items():
            totals[category] += total
            if total:
                print(f"{label}: {total} {category}", file=sys.stderr)
    return count, totals


def main():
    logging.getLogger("pypdf").disabled = True
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-term", action="append", default=[], help="Name or handle to check locally.")
    parser.add_argument("--include-output", type=Path, help="Optionally check generated text and PDF artifacts.")
    args = parser.parse_args()
    terms = sorted({term.strip().casefold() for term in args.private_term if term.strip()})
    worktree_count, worktree = audit(worktree_records(args.include_output), terms)
    history_count, history = audit(history_records(), terms)
    totals = {category: worktree[category] + history[category] for category in CATEGORIES}
    print(f"Audited {worktree_count} worktree files and {history_count} reachable Git objects.")
    print(" | ".join(f"{name}: {count}" for name, count in totals.items()))
    sys.exit(any(totals.values()))


if __name__ == "__main__":
    main()

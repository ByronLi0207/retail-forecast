"""Check the files that can enter version control and the local commit messages."""

import argparse
from pathlib import Path
import re
import subprocess
import sys
import unicodedata

from pypdf import PdfReader

EMAIL = re.compile(r"(?i)[A-Z0-9.!#$%&'*+\-/=?^_`{|}~]+@[A-Z0-9.-]+\.[A-Z]{2,}")
CJK_TERMS = ("CJK", "HIRAGANA", "KATAKANA", "HANGUL", "BOPOMOFO", "IDEOGRAPH")
TOKEN_NAMES = {"noreply" + "@example.com"}


def git(*args):
    return subprocess.check_output(["git", *args])


def read_text(path):
    if path.suffix == ".pdf":
        reader = PdfReader(str(path))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        return text + "\n" + "\n".join(str(value) for value in (reader.metadata or {}).values())
    if path.suffix == ".png":
        from PIL import Image

        with Image.open(path) as image:
            return "\n".join(value for value in image.info.values() if isinstance(value, str))
    return path.read_text(encoding="utf-8")


def audit(texts, private_terms):
    totals = {"CJK characters": 0, "local paths": 0, "email addresses": 0, "private terms": 0}
    local_prefix = "/" + "Users/"
    for label, text in texts:
        checks = {
            "CJK characters": sum(
                any(term in unicodedata.name(character, "") for term in CJK_TERMS)
                for character in text
                if not character.isascii()
            ),
            "local paths": text.count(local_prefix),
            "email addresses": sum(match.group(0) not in TOKEN_NAMES for match in EMAIL.finditer(text)),
            "private terms": sum(text.casefold().count(term.casefold()) for term in private_terms),
        }
        for category, total in checks.items():
            totals[category] += total
            if total:
                print(f"{label}: {total} {category}", file=sys.stderr)
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--private-term", action="append", default=[], help="Name or handle to check locally.")
    parser.add_argument("--include-output", type=Path, help="Optionally check generated text and PDF artifacts.")
    args = parser.parse_args()
    files = sorted({Path(name) for name in git("ls-files", "-co", "--exclude-standard", "-z").decode().split("\0") if name})
    if args.include_output:
        files.extend(
            path for path in args.include_output.iterdir()
            if path.is_file() and path.suffix in {".csv", ".json", ".html", ".pdf"}
        )
    texts = [(str(path), f"{path}\n{read_text(path)}") for path in files if path.is_file()]
    if subprocess.run(["git", "rev-parse", "--verify", "HEAD"], capture_output=True).returncode == 0:
        messages = git("log", "--format=%an%n%ae%n%cn%n%ce%n%B").decode()
        texts.append(("Commit identities and messages", messages))
    totals = audit(texts, [term for term in args.private_term if term.strip()])
    print(f"Audited {len(texts)} files or metadata records.")
    print(" | ".join(f"{name}: {count}" for name, count in totals.items()))
    sys.exit(any(totals.values()))


if __name__ == "__main__":
    main()

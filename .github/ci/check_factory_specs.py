"""Validate the reviewed document snapshot separately from release approval."""

import hashlib
import json
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]


def validate(root, index):
    paths = set()
    for row in index["documents"]:
        file = (root / row["path"]).resolve(strict=True)
        if not file.is_relative_to(root) or file in paths or file.suffix != ".md":
            raise ValueError("invalid_document")
        paths.add(file)
        if hashlib.sha256(file.read_bytes()).hexdigest() != row["sha256"]:
            raise ValueError("document_changed " + file.name)
        body = re.sub(
            r"~~~.*?~~~|~~~.*?$", "", file.read_text(encoding="utf8"), flags=re.S
        )
        for href in re.findall(r"\]\(([^)\s]+)\)", body):
            url = urlsplit(href)
            if url.scheme or url.netloc or not url.path:
                continue
            target = (file.parent / unquote(url.path)).resolve()
            if not target.is_relative_to(root) or not target.exists():
                raise ValueError("broken_link " + file.name + " " + href)
    if (
        len(paths) != 6
        or index["level"] != "implementation"
        or index["approved"] is not False
    ):
        raise ValueError("invalid_scope")


if __name__ == "__main__":
    validate(ROOT, json.loads((ROOT / "docs/ops/factory-specs.json").read_text()))

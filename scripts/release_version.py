"""Plan the next release from a full checkout, without creating or moving tags."""

import os
import re
import subprocess
from pathlib import Path

TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


def plan(ref: str) -> str | None:
    versions = {
        tuple(map(int, match.groups())): tag
        for tag in git("tag", "--list", "v*").splitlines()
        if (match := TAG.fullmatch(tag))
    }
    latest = max(versions, default=(0, 0, 0))
    previous = versions.get(latest)
    here = git("tag", "--points-at", "HEAD").splitlines()
    if ref.startswith("refs/tags/"):
        tag = ref.removeprefix("refs/tags/")
        if tag != previous or tag not in here:
            return None
        return tag
    if ref != "refs/heads/main":
        return None
    if previous:
        # Never roll latest back on a rerun or overtake a pending manual release.
        if previous in here or previous not in git("tag", "--merged", "HEAD").splitlines():
            return None
    major, minor, patch = latest
    subjects = git("log", "--format=%s", f"{previous}..HEAD" if previous else "HEAD").splitlines()
    if any(re.match(r"^\w+(?:\([^)]+\))?!:", subject) for subject in subjects):
        return f"v{major + 1}.0.0"
    if any(re.match(r"^feat(?:\([^)]+\))?:", subject) for subject in subjects):
        return f"v{major}.{minor + 1}.0"
    return f"v{major}.{minor}.{patch + 1}"


if __name__ == "__main__":
    version = plan(os.environ["GITHUB_REF"])
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        print(f"tag={version or ''}", file=output)
    print(f"Release {version}" if version else "Already tagged or superseded")

"""Safe GitHub URL and shorthand parser with SSRF and path-traversal validation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import unquote, urlsplit

ALLOWED_WEB_HOSTS = frozenset({"github.com", "www.github.com"})
ALLOWED_FETCH_HOSTS = frozenset(
    {"github.com", "www.github.com", "api.github.com", "codeload.github.com"}
)
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:(?:[/\\]|$)")


class GitHubUrlError(ValueError):
    """Raised when a GitHub URL or shorthand target is invalid or disallowed."""


@dataclass(frozen=True, slots=True)
class GitHubTarget:
    """Normalized GitHub repository, tree/subdir, or pull request target."""

    owner: str
    repo: str
    kind: Literal["repo", "tree", "pull"] = "repo"
    ref: str | None = None
    subdir: str = ""
    pr_number: int | None = None

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.repo}"

    @property
    def canonical_url(self) -> str:
        base = f"https://github.com/{self.owner}/{self.repo}"
        if self.kind == "pull" and self.pr_number is not None:
            return f"{base}/pull/{self.pr_number}"
        if self.kind == "tree" and self.ref:
            if self.subdir:
                return f"{base}/tree/{self.ref}/{self.subdir}"
            return f"{base}/tree/{self.ref}"
        return base

    @property
    def canonical_swap_path(self) -> str:
        base = f"/{self.owner}/{self.repo}"
        if self.kind == "pull" and self.pr_number is not None:
            return f"{base}/pull/{self.pr_number}"
        if self.kind == "tree" and self.ref:
            if self.subdir:
                return f"{base}/tree/{self.ref}/{self.subdir}"
            return f"{base}/tree/{self.ref}"
        return base


def is_explicit_local_path(raw: str) -> bool:
    """Return True if `raw` unambiguously looks like a local filesystem path."""
    text = raw.strip()
    if not text:
        return False
    if text.lower().startswith(("http://", "https://", "github.com/", "www.github.com/")):
        return False
    if "\\" in text or text.startswith(("/", "./", "../", "~")):
        return True
    if text in {".", ".."}:
        return True
    return bool(_WINDOWS_DRIVE_RE.match(text))


def _validate_segment(segment: str, label: str) -> str:
    cleaned = unquote(segment).strip()
    if not cleaned or cleaned in {".", ".."}:
        raise GitHubUrlError(f"Invalid GitHub {label}: {segment!r}")
    if "\x00" in cleaned or "/" in cleaned or "\\" in cleaned:
        raise GitHubUrlError(f"Invalid GitHub {label}: {segment!r}")
    if not _SEGMENT_RE.match(cleaned):
        raise GitHubUrlError(f"Invalid GitHub {label}: {segment!r}")
    return cleaned


def _validate_ref_or_subpath(parts: list[str], label: str) -> str:
    cleaned_parts: list[str] = []
    for part in parts:
        decoded = unquote(part).strip()
        if not decoded or decoded in {".", ".."} or "\x00" in decoded or "\\" in decoded:
            raise GitHubUrlError(f"Invalid GitHub {label}: {'/'.join(parts)!r}")
        if "/" in decoded:
            raise GitHubUrlError(f"Invalid GitHub {label}: {'/'.join(parts)!r}")
        cleaned_parts.append(decoded)
    return "/".join(cleaned_parts)


def parse_github_target(raw: str) -> GitHubTarget:
    """Parse a GitHub URL or `owner/repo` shorthand into a validated `GitHubTarget`."""
    text = raw.strip()
    if not text:
        raise GitHubUrlError("Repository target cannot be empty.")
    if "\x00" in text or "\\" in text:
        raise GitHubUrlError(f"Invalid GitHub target: {raw!r}")

    lowered = text.lower()
    if lowered.startswith(("http://", "https://")):
        parsed = urlsplit(text)
        host = (parsed.hostname or "").lower()
        if parsed.scheme not in {"http", "https"} or host not in ALLOWED_WEB_HOSTS:
            raise GitHubUrlError(
                f"Only public github.com URLs are supported (got {parsed.hostname or raw!r})."
            )
        if parsed.username or parsed.password or parsed.port is not None:
            raise GitHubUrlError("Credentials and custom ports are not allowed in GitHub URLs.")
        raw_path = parsed.path
    elif "://" in text:
        raise GitHubUrlError("Only https://github.com URLs are supported.")
    elif lowered.startswith(("github.com/", "www.github.com/")):
        parsed = urlsplit(f"https://{text}")
        host = (parsed.hostname or "").lower()
        if host not in ALLOWED_WEB_HOSTS or parsed.port is not None:
            raise GitHubUrlError(f"Invalid GitHub host in {raw!r}.")
        raw_path = parsed.path
    else:
        if is_explicit_local_path(text):
            raise GitHubUrlError(f"Target looks like a local filesystem path: {raw!r}")
        raw_path = text.split("?", 1)[0].split("#", 1)[0]

    parts = [p for p in raw_path.strip("/").split("/") if p]
    if len(parts) < 2:
        raise GitHubUrlError(
            f"Expected GitHub owner/repo URL or shorthand (got {raw!r})."
        )

    owner = _validate_segment(parts[0], "owner")
    repo_raw = parts[1]
    if len(parts) == 2 and repo_raw.endswith(".git"):
        repo_raw = repo_raw[:-4]
    repo = _validate_segment(repo_raw, "repository")

    if len(parts) == 2:
        return GitHubTarget(owner=owner, repo=repo, kind="repo")

    subkind = parts[2].lower()
    if subkind == "tree" and len(parts) >= 4:
        ref = _validate_ref_or_subpath([parts[3]], "ref")
        subdir = _validate_ref_or_subpath(parts[4:], "subdir") if len(parts) > 4 else ""
        return GitHubTarget(
            owner=owner,
            repo=repo,
            kind="tree",
            ref=ref,
            subdir=subdir,
        )

    if subkind == "pull" and len(parts) >= 4:
        pr_str = parts[3]
        if not pr_str.isdigit():
            raise GitHubUrlError(f"Invalid pull request number: {pr_str!r}")
        pr_num = int(pr_str)
        if pr_num < 1:
            raise GitHubUrlError(f"Invalid pull request number: {pr_str!r}")
        if len(parts) > 4 and parts[4].lower() not in {"files", "commits", "checks"}:
            raise GitHubUrlError(f"Unsupported pull request sub-path: {raw!r}")
        return GitHubTarget(
            owner=owner,
            repo=repo,
            kind="pull",
            pr_number=pr_num,
        )

    raise GitHubUrlError(
        f"Unsupported GitHub path format: {raw!r}. "
        "Supported formats: owner/repo, /tree/<ref>/<subdir>, or /pull/<id>."
    )

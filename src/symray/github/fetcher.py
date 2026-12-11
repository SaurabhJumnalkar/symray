"""Safe HTTPS GitHub metadata, PR, and zipball fetcher with zip-slip and size guards."""

from __future__ import annotations

import io
import stat
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx

from symray.config import Settings
from symray.core.models import RepoMeta
from symray.core.parser_base import IGNORED_DIRS
from symray.core.registry import SUPPORTED_EXTENSIONS
from symray.github.url_parser import ALLOWED_FETCH_HOSTS, GitHubTarget

_EXTRACT_CONFIG_FILES = frozenset(
    {"tsconfig.json", "jsconfig.json", "package.json", "go.mod", "cargo.toml"}
)

API_BASE = "https://api.github.com"
MAX_REDIRECTS = 5
MAX_PR_FILE_PAGES = 3
PR_FILES_PER_PAGE = 100
_CHUNK_SIZE = 65536


class GitHubFetchError(RuntimeError):
    """Error raised during GitHub API metadata resolution or archive extraction."""

    def __init__(self, message: str, status_code: int = 502) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class PullRequestFile:
    """A changed file reported by the GitHub Pull Request Files API."""

    filename: str
    status: str
    previous_filename: str = ""
    additions: int = 0
    deletions: int = 0


@dataclass(frozen=True, slots=True)
class PullRequestInfo:
    """Resolved GitHub pull request metadata."""

    number: int
    title: str
    html_url: str
    state: str
    head_sha: str
    head_ref: str
    base_ref: str
    head_repo_full_name: str = ""
    merge_commit_sha: str = ""


@dataclass(frozen=True, slots=True)
class CheckedOutRepo:
    """Extracted GitHub repository snapshot ready for AST parsing."""

    meta: RepoMeta
    scan_root: Path
    repo_root: Path
    pr_info: PullRequestInfo | None = None


def validate_https_github_url(url: str) -> str:
    """Enforce HTTPS and strict GitHub host allowlist (SSRF protection)."""
    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in ALLOWED_FETCH_HOSTS:
        raise GitHubFetchError(
            f"Blocked disallowed host or scheme: {url!r}",
            status_code=400,
        )
    if parsed.username or parsed.password or parsed.port is not None:
        raise GitHubFetchError(
            f"Blocked URL with credentials or custom port: {url!r}",
            status_code=400,
        )
    return url


def _is_symlink_or_special(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0o170000
    if mode == 0:
        return False
    if stat.S_ISLNK(mode):
        return True
    return not (stat.S_ISREG(mode) or stat.S_ISDIR(mode))


def _validate_zip_member_path(raw_name: str) -> list[str]:
    if not raw_name or "\x00" in raw_name or "\\" in raw_name:
        raise GitHubFetchError(f"Unsafe archive entry path: {raw_name!r}", status_code=400)
    if raw_name.startswith("/"):
        raise GitHubFetchError(f"Absolute path in archive: {raw_name!r}", status_code=400)
    parts = [p for p in raw_name.split("/") if p]
    if not parts:
        return []
    if len(parts[0]) >= 2 and parts[0][1] == ":" and parts[0][0].isalpha():
        raise GitHubFetchError(f"Drive path in archive: {raw_name!r}", status_code=400)
    for part in parts:
        if part in {".", ".."}:
            raise GitHubFetchError(
                f"Path traversal detected in archive: {raw_name!r}",
                status_code=400,
            )
    return parts


def safe_extract_zip(
    archive_bytes: bytes,
    dest_dir: Path,
    *,
    subdir: str = "",
    max_decompressed_bytes: int = 100 * 1024 * 1024,
    max_file_bytes: int = 5 * 1024 * 1024,
    max_py_files: int = 1500,
    max_config_files: int = 100,
) -> Path:
    """Safely extract supported source and JS/TS config files from a GitHub zipball.

    Protects against zip-slip traversal, symlinks, zip bombs (per-file and total
    decompressed byte caps), and excessive source/config file counts. Never executes
    any extracted code.
    """
    extract_root = dest_dir.resolve()
    extract_root.mkdir(parents=True, exist_ok=True)
    norm_subdir = subdir.replace("\\", "/").strip("/")

    try:
        zf = zipfile.ZipFile(io.BytesIO(archive_bytes))
    except zipfile.BadZipFile as exc:
        raise GitHubFetchError(
            "Downloaded archive is not a valid zip file.",
            status_code=502,
        ) from exc

    with zf:
        entries: list[tuple[zipfile.ZipInfo, list[str]]] = []
        for info in zf.infolist():
            if _is_symlink_or_special(info):
                raise GitHubFetchError(
                    f"Blocked symlink or special file in archive: {info.filename!r}",
                    status_code=400,
                )
            parts = _validate_zip_member_path(info.filename)
            if parts:
                entries.append((info, parts))

        if not entries:
            raise GitHubFetchError("Repository archive is empty.", status_code=404)

        # Detect single GitHub wrapper folder (e.g. `owner-repo-sha/...`)
        first_segments = {parts[0] for _, parts in entries}
        has_single_root = len(first_segments) == 1 and any(
            info.is_dir() or len(parts) > 1 for info, parts in entries
        )

        subdir_prefix = f"{norm_subdir}/" if norm_subdir else ""
        subdir_seen = not bool(norm_subdir)
        source_count = 0
        config_count = 0
        total_bytes = 0

        for info, parts in entries:
            rel_parts = parts[1:] if has_single_root else parts
            if not rel_parts:
                continue
            rel_posix = "/".join(rel_parts)

            if norm_subdir and (
                rel_posix == norm_subdir or rel_posix.startswith(subdir_prefix)
            ):
                subdir_seen = True

            if info.is_dir():
                continue
            if any(seg in IGNORED_DIRS for seg in rel_parts[:-1]):
                continue

            lowered_name = rel_parts[-1].lower()
            is_source = lowered_name.endswith(SUPPORTED_EXTENSIONS)
            is_config = lowered_name in _EXTRACT_CONFIG_FILES
            if not is_source and not is_config:
                continue

            if is_source:
                source_count += 1
                if source_count > max_py_files:
                    raise GitHubFetchError(
                        f"Repository exceeds the limit of {max_py_files} source files.",
                        status_code=413,
                    )
            elif is_config:
                config_count += 1
                if config_count > max_config_files:
                    raise GitHubFetchError(
                        f"Repository exceeds the limit of {max_config_files} config files.",
                        status_code=413,
                    )

            target_path = (extract_root / rel_posix).resolve()
            if not target_path.is_relative_to(extract_root):
                raise GitHubFetchError(
                    f"Blocked zip-slip extraction path: {info.filename!r}",
                    status_code=400,
                )
            target_path.parent.mkdir(parents=True, exist_ok=True)

            file_bytes = 0
            with zf.open(info, "r") as src, target_path.open("wb") as dst:
                while True:
                    chunk = src.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    file_bytes += len(chunk)
                    if file_bytes > max_file_bytes:
                        raise GitHubFetchError(
                            f"File '{rel_posix}' exceeds per-file safety size limit.",
                            status_code=413,
                        )
                    total_bytes += len(chunk)
                    if total_bytes > max_decompressed_bytes:
                        raise GitHubFetchError(
                            "Decompressed repository exceeds safety size limit.",
                            status_code=413,
                        )
                    dst.write(chunk)

    if norm_subdir and not subdir_seen:
        raise GitHubFetchError(
            f"Subdirectory '{norm_subdir}' not found in repository.",
            status_code=404,
        )

    scan_root = (extract_root / norm_subdir).resolve() if norm_subdir else extract_root
    if not scan_root.is_relative_to(extract_root) or not scan_root.is_dir():
        raise GitHubFetchError(
            f"Subdirectory '{norm_subdir}' not found in repository.",
            status_code=404,
        )
    return scan_root


class GitHubFetcher:
    """Safe, zero-clone HTTPS GitHub client for metadata, PR diffs, and zipballs."""

    def __init__(
        self,
        settings: Settings,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self._external_client = client
        self._headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "SymRay/0.1",
        }
        if settings.github_token:
            self._headers["Authorization"] = f"Bearer {settings.github_token}"

    @contextmanager
    def _client_ctx(self) -> Iterator[httpx.Client]:
        if self._external_client is not None:
            yield self._external_client
            return
        with httpx.Client(
            timeout=httpx.Timeout(20.0, connect=10.0),
            follow_redirects=False,
        ) as client:
            yield client

    def _headers_for_url(self, url: str) -> dict[str, str]:
        host = (urlsplit(url).hostname or "").lower()
        if host == "api.github.com":
            return dict(self._headers)
        return {
            "User-Agent": self._headers["User-Agent"],
            "Accept": "*/*",
        }

    def _raise_for_http_status(self, response: httpx.Response, context: str) -> None:
        status = response.status_code
        if 200 <= status < 300:
            return
        remaining = response.headers.get("X-RateLimit-Remaining", "")
        if status == 429 or (status == 403 and remaining == "0"):
            raise GitHubFetchError(
                "GitHub API rate limit exceeded. Configure GITHUB_TOKEN or retry later.",
                status_code=429,
            )
        if status == 403:
            raise GitHubFetchError(
                f"GitHub access denied for {context} (private repo or rate limit).",
                status_code=403,
            )
        if status == 404:
            raise GitHubFetchError(
                f"{context} not found on GitHub (or repository is private).",
                status_code=404,
            )
        if status == 422:
            raise GitHubFetchError(
                f"GitHub rejected reference or query for {context}.",
                status_code=404,
            )
        raise GitHubFetchError(
            f"GitHub returned HTTP {status} for {context}.",
            status_code=502,
        )

    def _get_json(self, client: httpx.Client, url: str, context: str) -> object:
        current = validate_https_github_url(url)
        try:
            for _ in range(MAX_REDIRECTS + 1):
                resp = client.get(current, headers=self._headers_for_url(current))
                if resp.status_code in {301, 302, 303, 307, 308}:
                    location = resp.headers.get("Location")
                    if not location:
                        raise GitHubFetchError(
                            f"GitHub redirect missing Location for {context}.",
                            status_code=502,
                        )
                    current = validate_https_github_url(urljoin(current, location))
                    continue
                self._raise_for_http_status(resp, context)
                return resp.json()
        except GitHubFetchError:
            raise
        except httpx.TimeoutException as exc:
            raise GitHubFetchError(f"Timed out fetching {context} from GitHub.", 504) from exc
        except httpx.HTTPError as exc:
            raise GitHubFetchError(f"Network error fetching {context}: {exc}", 502) from exc

        raise GitHubFetchError(f"Too many redirects fetching {context}.", status_code=502)

    def _download_zipball_bytes(
        self,
        client: httpx.Client,
        url: str,
        context: str,
    ) -> bytes:
        current = validate_https_github_url(url)
        max_bytes = self.settings.max_download_bytes
        try:
            for _ in range(MAX_REDIRECTS + 1):
                with client.stream(
                    "GET",
                    current,
                    headers=self._headers_for_url(current),
                ) as resp:
                    if resp.status_code in {301, 302, 303, 307, 308}:
                        location = resp.headers.get("Location")
                        if not location:
                            raise GitHubFetchError(
                                f"Archive redirect missing Location for {context}.",
                                status_code=502,
                            )
                        current = validate_https_github_url(urljoin(current, location))
                        continue

                    self._raise_for_http_status(resp, context)
                    content_len = resp.headers.get("Content-Length")
                    if content_len and content_len.isdigit() and int(content_len) > max_bytes:
                        raise GitHubFetchError(
                            f"Repository archive exceeds {max_bytes // (1024 * 1024)} MB cap.",
                            status_code=413,
                        )

                    buf = io.BytesIO()
                    total = 0
                    for chunk in resp.iter_bytes(_CHUNK_SIZE):
                        total += len(chunk)
                        if total > max_bytes:
                            raise GitHubFetchError(
                                f"Repository archive exceeds {max_bytes // (1024 * 1024)} MB cap.",
                                status_code=413,
                            )
                        buf.write(chunk)
                    return buf.getvalue()
        except GitHubFetchError:
            raise
        except httpx.TimeoutException as exc:
            raise GitHubFetchError(f"Timed out downloading archive for {context}.", 504) from exc
        except httpx.HTTPError as exc:
            raise GitHubFetchError(f"Network error downloading {context}: {exc}", 502) from exc

        raise GitHubFetchError(f"Too many redirects downloading {context}.", status_code=502)

    def resolve_snapshot_metadata(
        self,
        target: GitHubTarget,
    ) -> tuple[str, str, PullRequestInfo | None]:
        """Resolve `(ref, commit_sha, pr_info)` without downloading the archive yet."""
        with self._client_ctx() as client:
            repo_data = self._get_json(
                client,
                f"{API_BASE}/repos/{target.owner}/{target.repo}",
                f"repository {target.full_name}",
            )
            if not isinstance(repo_data, dict):
                raise GitHubFetchError("Unexpected GitHub repository response.", status_code=502)
            if repo_data.get("private") and not self.settings.github_token:
                raise GitHubFetchError(
                    f"Repository {target.full_name} is private.",
                    status_code=403,
                )

            if target.kind == "pull" and target.pr_number is not None:
                pr_info = self._fetch_pr_info(client, target.owner, target.repo, target.pr_number)
                return pr_info.head_ref, pr_info.head_sha, pr_info

            resolved_ref = target.ref or str(repo_data.get("default_branch") or "main")
            commit_data = self._get_json(
                client,
                f"{API_BASE}/repos/{target.owner}/{target.repo}/commits/{resolved_ref}",
                f"ref '{resolved_ref}' in {target.full_name}",
            )
            if not isinstance(commit_data, dict) or not commit_data.get("sha"):
                raise GitHubFetchError(
                    f"Could not resolve commit SHA for {target.full_name}@{resolved_ref}.",
                    status_code=502,
                )
            return resolved_ref, str(commit_data["sha"]), None

    def _fetch_pr_info(
        self,
        client: httpx.Client,
        owner: str,
        repo: str,
        pr_number: int,
    ) -> PullRequestInfo:
        pr_data = self._get_json(
            client,
            f"{API_BASE}/repos/{owner}/{repo}/pulls/{pr_number}",
            f"PR #{pr_number} in {owner}/{repo}",
        )
        if not isinstance(pr_data, dict):
            raise GitHubFetchError("Unexpected GitHub pull request response.", status_code=502)

        head = pr_data.get("head") or {}
        base = pr_data.get("base") or {}
        head_sha = str(head.get("sha") or "")
        if not head_sha:
            raise GitHubFetchError(
                f"PR #{pr_number} does not have a resolvable head commit.",
                status_code=404,
            )
        head_repo = head.get("repo") or {}
        head_repo_full_name = (
            str(head_repo.get("full_name") or "") if isinstance(head_repo, dict) else ""
        )

        return PullRequestInfo(
            number=int(pr_data.get("number") or pr_number),
            title=str(pr_data.get("title") or f"PR #{pr_number}"),
            html_url=str(
                pr_data.get("html_url") or f"https://github.com/{owner}/{repo}/pull/{pr_number}"
            ),
            state=str(pr_data.get("state") or "open"),
            head_sha=head_sha,
            head_ref=str(head.get("ref") or head_sha[:12]),
            base_ref=str(base.get("ref") or "main"),
            head_repo_full_name=head_repo_full_name,
            merge_commit_sha=str(pr_data.get("merge_commit_sha") or ""),
        )

    def fetch_pr_files(
        self,
        owner: str,
        repo: str,
        pr_number: int,
    ) -> tuple[PullRequestInfo, list[PullRequestFile]]:
        """Fetch PR metadata and up to 300 changed files (3 pages x 100)."""
        with self._client_ctx() as client:
            pr_info = self._fetch_pr_info(client, owner, repo, pr_number)
            files: list[PullRequestFile] = []
            for page in range(1, MAX_PR_FILE_PAGES + 1):
                url = (
                    f"{API_BASE}/repos/{owner}/{repo}/pulls/{pr_number}/files"
                    f"?per_page={PR_FILES_PER_PAGE}&page={page}"
                )
                batch = self._get_json(
                    client,
                    url,
                    f"changed files for PR #{pr_number} in {owner}/{repo}",
                )
                if not isinstance(batch, list):
                    raise GitHubFetchError("Unexpected PR files response.", status_code=502)
                for item in batch:
                    if not isinstance(item, dict):
                        continue
                    filename = str(item.get("filename") or "").replace("\\", "/").strip("/")
                    if not filename:
                        continue
                    files.append(
                        PullRequestFile(
                            filename=filename,
                            status=str(item.get("status") or "modified"),
                            previous_filename=str(item.get("previous_filename") or "")
                            .replace("\\", "/")
                            .strip("/"),
                            additions=int(item.get("additions") or 0),
                            deletions=int(item.get("deletions") or 0),
                        )
                    )
                if len(batch) < PR_FILES_PER_PAGE:
                    break
            return pr_info, files

    @contextmanager
    def checkout_archive(
        self,
        target: GitHubTarget,
        *,
        resolved_ref: str,
        commit_sha: str,
        pr_info: PullRequestInfo | None = None,
    ) -> Iterator[CheckedOutRepo]:
        """Download and safely extract a zipball into an auto-cleaned temp directory."""
        archive_bytes: bytes | None = None
        with self._client_ctx() as client:
            candidate_repos = [target.full_name]
            if (
                pr_info is not None
                and pr_info.head_repo_full_name
                and pr_info.head_repo_full_name != target.full_name
            ):
                candidate_repos.append(pr_info.head_repo_full_name)

            last_err: GitHubFetchError | None = None
            for idx, repo_slug in enumerate(candidate_repos):
                zip_url = f"{API_BASE}/repos/{repo_slug}/zipball/{commit_sha}"
                try:
                    archive_bytes = self._download_zipball_bytes(
                        client,
                        zip_url,
                        f"archive {repo_slug}@{commit_sha[:12]}",
                    )
                    break
                except GitHubFetchError as exc:
                    last_err = exc
                    if exc.status_code == 404 and idx + 1 < len(candidate_repos):
                        continue
                    # Graceful fallback if fork was deleted and merge_commit_sha exists
                    if (
                        exc.status_code == 404
                        and pr_info is not None
                        and pr_info.merge_commit_sha
                    ):
                        merge_url = (
                            f"{API_BASE}/repos/{target.full_name}/zipball/{pr_info.merge_commit_sha}"
                        )
                        archive_bytes = self._download_zipball_bytes(
                            client,
                            merge_url,
                            f"merge archive {target.full_name}@{pr_info.merge_commit_sha[:12]}",
                        )
                        break
                    raise

            if archive_bytes is None:
                if last_err is not None:
                    raise last_err
                raise GitHubFetchError("Failed to download repository archive.", status_code=502)

        with tempfile.TemporaryDirectory(prefix="symray_gh_") as tmp_dir:
            repo_root = Path(tmp_dir) / "repo"
            scan_root = safe_extract_zip(
                archive_bytes,
                repo_root,
                subdir=target.subdir,
                max_decompressed_bytes=self.settings.max_decompressed_bytes,
                max_file_bytes=self.settings.max_file_bytes,
                max_py_files=self.settings.max_py_files,
                max_config_files=self.settings.max_config_files,
            )
            meta = RepoMeta(
                repo_name=target.full_name,
                source_url=target.canonical_url,
                ref=resolved_ref,
                commit_sha=commit_sha,
                subdir=target.subdir,
                indexed_at=datetime.now(UTC).isoformat(),
            )
            yield CheckedOutRepo(
                meta=meta,
                scan_root=scan_root,
                repo_root=repo_root,
                pr_info=pr_info,
            )

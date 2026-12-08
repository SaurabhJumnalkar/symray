"""Zero-infrastructure GitHub ingestion, caching, and PR blast-radius analysis."""

from repograph.github.cache import CachedSnapshot, SnapshotCache
from repograph.github.fetcher import (
    CheckedOutRepo,
    GitHubFetcher,
    GitHubFetchError,
    PullRequestFile,
    PullRequestInfo,
    safe_extract_zip,
)
from repograph.github.pr_impact import (
    PrChangedFile,
    PrImpactResult,
    PrMeta,
    analyze_pr_impact,
)
from repograph.github.url_parser import (
    GitHubTarget,
    GitHubUrlError,
    is_explicit_local_path,
    parse_github_target,
)

__all__ = [
    "CachedSnapshot",
    "CheckedOutRepo",
    "GitHubFetchError",
    "GitHubFetcher",
    "GitHubTarget",
    "GitHubUrlError",
    "PrChangedFile",
    "PrImpactResult",
    "PrMeta",
    "PullRequestFile",
    "PullRequestInfo",
    "SnapshotCache",
    "analyze_pr_impact",
    "is_explicit_local_path",
    "parse_github_target",
    "safe_extract_zip",
]

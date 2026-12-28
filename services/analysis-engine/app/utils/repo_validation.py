"""Input validation for user-supplied repo URLs, branches, and paths.

The ATX analysis/transform pipelines run ``git`` and the ATX CLI against
externally submitted repositories. Repo URLs, branches (split from the URL on
``#``), and config paths are untrusted input. A crafted value (e.g. one starting
with ``-`` interpreted as an option, or a path escaping the workspace) can alter
command behaviour. Validate/allow-list every value before it reaches a subprocess
call, and always pass user values after a ``--`` end-of-options separator.
"""
import base64
import os
import re
from typing import Iterable, Optional, Tuple
from urllib.parse import urlparse

# Allowed URL schemes for cloning.
_ALLOWED_SCHEMES = {"https"}

# Allowed hosts for cloning. Extend via ATX_ALLOWED_REPO_HOSTS (comma-separated).
_DEFAULT_ALLOWED_HOSTS = {"github.com", "gitlab.com", "bitbucket.org"}

# The only host GITHUB_TOKEN is ever sent to.
GIT_TOKEN_HOST = "github.com"

# Branch names: git-ref-safe subset. No leading '-', no '..', no whitespace.
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/-]+$")


def _allowed_hosts() -> set:
    extra = os.environ.get("ATX_ALLOWED_REPO_HOSTS", "")
    hosts = set(_DEFAULT_ALLOWED_HOSTS)
    hosts.update(h.strip().lower() for h in extra.split(",") if h.strip())
    return hosts


def validate_branch(branch: Optional[str]) -> str:
    """Return a validated branch name, defaulting to 'main'.

    Raises ValueError for values that are empty-after-default, start with '-',
    contain '..', or include characters outside the allow-list.
    """
    b = (branch or "main").strip()
    if b.startswith("-"):
        raise ValueError(f"invalid branch (must not start with '-'): {b!r}")
    if ".." in b:
        raise ValueError(f"invalid branch (must not contain '..'): {b!r}")
    if not _BRANCH_RE.fullmatch(b):
        raise ValueError(f"invalid branch name: {b!r}")
    return b


def validate_repo_url(url: str, extra_hosts: Optional[Iterable[str]] = None) -> str:
    """Return a validated clone URL (scheme/host allow-listed, no option injection).

    The host is compared exactly against the allow-list after parsing the URL,
    so look-alike values such as ``https://github.com.evil.example/x`` or
    ``https://evil.example/github.com/x`` are rejected. URLs carrying
    credentials (``user@host``) or a non-default port are rejected too.

    *extra_hosts* adds exact hostnames for one caller (on top of the default
    list and ``ATX_ALLOWED_REPO_HOSTS``).

    Raises ValueError for disallowed schemes/hosts or values that could be
    interpreted as a command-line option.
    """
    if not url or not url.strip():
        raise ValueError("empty repo URL")
    u = url.strip()
    if u.startswith("-"):
        raise ValueError(f"invalid repo URL (must not start with '-'): {u!r}")
    parsed = urlparse(u)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise ValueError(f"disallowed URL scheme: {parsed.scheme!r} (allowed: {sorted(_ALLOWED_SCHEMES)})")
    if "@" in parsed.netloc:
        raise ValueError("repo URL must not contain credentials")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("invalid port in repo URL")
    if port is not None:
        raise ValueError("repo URL must not specify a port")
    host = (parsed.hostname or "").lower()
    allowed = _allowed_hosts() | {h.strip().lower() for h in (extra_hosts or []) if h.strip()}
    if host not in allowed:
        raise ValueError(f"disallowed repo host: {host!r} (allowed: {sorted(allowed)})")
    return u


def is_token_host(url: str) -> bool:
    """True only for https URLs whose host is exactly github.com (no port/userinfo)."""
    parsed = urlparse(url)
    try:
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme.lower() == "https"
        and (parsed.hostname or "").lower() == GIT_TOKEN_HOST
        and "@" not in parsed.netloc
        and port is None
    )


def git_auth_env(clean_url: str, token: str, base_env: Optional[dict] = None) -> dict:
    """Return an environment for ``git`` that authenticates to github.com only.

    The token is never put in the URL (so it is not in the process list,
    ``.git/config`` or git's error output). Instead it is passed through the
    environment as ``http.https://github.com/.extraheader``, which git only
    sends for URLs under ``https://github.com/``. For any other host, or when
    no token is configured, no credential is added and the clone is
    anonymous. GITHUB_TOKEN is a GitHub credential and must never reach
    another host, including other allow-listed hosts or ATX_ALLOWED_REPO_HOSTS.

    Existing ``GIT_CONFIG_*`` entries in *base_env* (default ``os.environ``)
    are kept. Interactive prompts are disabled.
    """
    env = dict(os.environ if base_env is None else base_env)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if not token or not is_token_host(clean_url):
        return env
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    try:
        n = int(env.get("GIT_CONFIG_COUNT", "0") or 0)
    except ValueError:
        n = 0
    env[f"GIT_CONFIG_KEY_{n}"] = f"http.https://{GIT_TOKEN_HOST}/.extraheader"
    env[f"GIT_CONFIG_VALUE_{n}"] = f"AUTHORIZATION: basic {basic}"
    env["GIT_CONFIG_COUNT"] = str(n + 1)
    return env


def split_and_validate(repo_url: str) -> Tuple[str, Optional[str]]:
    """Split a ``url#branch`` value and validate both parts.

    Returns (clean_url, branch|None). The branch is only validated when present;
    callers that always need a branch should use ``validate_branch`` on the result.
    """
    raw = repo_url
    branch: Optional[str] = None
    if "#" in raw:
        raw, raw_branch = raw.rsplit("#", 1)
        branch = validate_branch(raw_branch)
    clean_url = validate_repo_url(raw)
    return clean_url, branch


def validate_config_path(config_path: str, expected_root: str) -> str:
    """Confirm *config_path* resolves inside *expected_root*.

    Raises ValueError if the resolved path escapes the expected directory.
    """
    root = os.path.realpath(expected_root)
    resolved = os.path.realpath(config_path)
    if os.path.commonpath([root, resolved]) != root:
        raise ValueError(f"config path escapes expected directory: {config_path!r}")
    return resolved

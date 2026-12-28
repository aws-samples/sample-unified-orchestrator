"""Regression tests: GITHUB_TOKEN must not reach a user-supplied host.

1. Repo URLs are validated by exact hostname, and GITHUB_TOKEN is only ever
   sent to github.com, through a header scoped to https://github.com/ (never
   in the clone URL).
2. Viewers can't call routes that write data or start work.
"""

import base64
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

os.environ.setdefault("APP_ENV", "development")

import pytest
from app.main import create_app
from app.utils import repo_validation as rv
from app.utils.auth import User, get_current_user, require_privileged
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

TOKEN = "ghp_test_token_value"

LOOKALIKES = [
    # The report's URL shape: github.com only in the path.
    "https://attacker.example/git/github.com/victim-org/payments-service.git",
    "https://github.com.attacker.example/org/repo.git",
    "https://attacker.example/?github.com",
    "https://attacker.example#github.com",
    "https://github.com@attacker.example/org/repo.git",
    "https://notgithub.com/org/repo.git",
]


def _sends_token(env):
    """True if *env* would make git send TOKEN anywhere."""
    blob = " ".join(f"{k}={v}" for k, v in env.items())
    encoded = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    return TOKEN in blob or encoded in blob


def _header_scope(env):
    n = int(env.get("GIT_CONFIG_COUNT", "0"))
    return [
        env[f"GIT_CONFIG_KEY_{i}"]
        for i in range(n)
        if env[f"GIT_CONFIG_KEY_{i}"].endswith("extraheader")
    ]


# --- exact-hostname validation ---------------------------------------------------
@pytest.mark.parametrize(
    "url",
    LOOKALIKES
    + [
        "http://github.com/org/repo.git",
        "https://user:pw@github.com/org/repo.git",
        "https://github.com:8443/org/repo.git",
        "git@github.com:org/repo.git",
    ],
)
def test_validate_repo_url_rejects_lookalikes_and_credentials(url):
    with pytest.raises(ValueError):
        rv.validate_repo_url(url)


def test_validate_repo_url_accepts_exact_hosts():
    assert rv.validate_repo_url("https://github.com/org/repo.git")
    assert rv.validate_repo_url("https://GitHub.com/org/repo")
    assert rv.validate_repo_url("https://gitlab.com/org/repo.git")
    with pytest.raises(ValueError):
        rv.validate_repo_url("https://dev.azure.com/org/p/_git/r")
    assert rv.validate_repo_url(
        "https://dev.azure.com/org/p/_git/r", extra_hosts=["dev.azure.com"]
    )


# --- token only for github.com, never in the URL ---------------------------------
def test_git_auth_env_scopes_token_to_github_com():
    env = rv.git_auth_env("https://github.com/org/r.git", TOKEN, base_env={})
    assert _header_scope(env) == ["http.https://github.com/.extraheader"]
    assert _sends_token(env) and env["GIT_TERMINAL_PROMPT"] == "0"


@pytest.mark.parametrize(
    "url",
    [
        "https://gitlab.com/org/r.git",
        "https://bitbucket.org/org/r.git",
        "https://github.example.com/org/r.git",
        *LOOKALIKES,
    ],
)
def test_git_auth_env_sends_no_token_elsewhere(url):
    env = rv.git_auth_env(url, TOKEN, base_env={})
    assert not _sends_token(env) and _header_scope(env) == []


def test_git_auth_env_keeps_existing_git_config_entries():
    base = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "core.x",
        "GIT_CONFIG_VALUE_0": "1",
    }
    env = rv.git_auth_env("https://github.com/org/r.git", TOKEN, base_env=base)
    assert env["GIT_CONFIG_COUNT"] == "2" and env["GIT_CONFIG_KEY_0"] == "core.x"


def test_git_only_sends_header_to_github_com(tmp_path):
    """Ask real git which config applies to each URL."""
    env = rv.git_auth_env(
        "https://github.com/org/r.git",
        TOKEN,
        base_env={**os.environ, "HOME": str(tmp_path)},
    )

    def header_for(url):
        r = subprocess.run(
            ["git", "config", "--get-urlmatch", "http.extraheader", url],
            capture_output=True,
            text=True,
            env=env,
            cwd=tmp_path,
        )
        return r.stdout.strip()

    assert header_for("https://github.com/org/r.git/info/refs").startswith(
        "AUTHORIZATION: basic "
    )
    for url in LOOKALIKES:
        if url.startswith("https://github.com@"):
            continue  # rejected by validate_repo_url before git runs
        assert header_for(url) == "", url


def _scm_service():
    from app.services import scm_service as mod

    svc = mod.SCMService.__new__(mod.SCMService)
    svc._git_credential = TOKEN
    svc.workspace_dir = Path("/tmp/vdp-test-ws")
    return mod, svc


@pytest.mark.parametrize("url", LOOKALIKES)
def test_risk_clone_rejects_lookalike_host_and_never_clones(url):
    mod, svc = _scm_service()
    with patch.object(mod, "GIT_AVAILABLE", True), patch.object(
        mod, "Repo", create=True
    ) as repo:
        result = svc._clone_repository(url)
    assert result["success"] is False
    repo.clone_from.assert_not_called()


@pytest.mark.parametrize(
    "url,expect_token",
    [
        ("https://github.com/org/repo.git", True),
        ("https://gitlab.com/org/repo.git", False),
        ("https://dev.azure.com/org/p/_git/repo", False),
    ],
)
def test_risk_clone_sends_token_only_to_github(url, expect_token):
    mod, svc = _scm_service()
    with patch.object(mod, "GIT_AVAILABLE", True), patch.object(
        mod, "Repo", create=True
    ) as repo, patch.object(svc, "_get_directory_size", return_value=1), patch.object(
        svc, "_extract_repo_name", return_value="repo"
    ):
        assert svc._clone_repository(url)["success"]
    args, kwargs = repo.clone_from.call_args
    assert TOKEN not in args[0]  # never in the URL
    assert _sends_token(kwargs["env"]) is expect_token


@pytest.mark.parametrize(
    "url,expect_token",
    [
        ("https://github.com/org/repo.git#main", True),
        ("https://gitlab.com/org/repo.git#main", False),
    ],
)
def test_atx_clone_sends_token_only_to_github(url, expect_token, monkeypatch, tmp_path):
    from app.services import atx_service

    monkeypatch.setattr(atx_service.Config, "GITHUB_TOKEN", TOKEN)
    svc = atx_service.ATXService.__new__(atx_service.ATXService)
    run = MagicMock(return_value=MagicMock(returncode=0, stderr=""))
    with patch.object(atx_service.subprocess, "run", run):
        assert svc._clone_repo(url, str(tmp_path / "r"))["success"]
    cmd, kwargs = run.call_args.args[0], run.call_args.kwargs
    assert not any(TOKEN in part for part in cmd)
    assert _sends_token(kwargs["env"]) is expect_token


# --- routes that write data need the privileged persona --------------------------
READ_ONLY_POSTS = {("POST", "/api/v1/ara/atx/status")}


def _api_routes():
    # Walk the routers directly: app.routes can hold included-router wrappers,
    # which would make a check over app.routes pass without checking anything.
    from app.api.atx import router as atx
    from app.api.patterns import router as patterns
    from app.api.risk import router as risk
    from app.api.wave import router as wave

    return [
        r
        for rt in (atx, patterns, risk, wave)
        for r in rt.routes
        if isinstance(r, APIRoute)
    ]


def _depends_on(route, dep):
    stack = list(route.dependant.dependencies)
    while stack:
        d = stack.pop()
        if d.call is dep:
            return True
        stack.extend(d.dependencies)
    return False


def test_every_mutating_route_requires_privileged():
    mutating = [
        (m, r)
        for r in _api_routes()
        for m in r.methods & {"POST", "PUT", "PATCH", "DELETE"}
        if (m, r.path) not in READ_ONLY_POSTS
    ]
    assert len(mutating) >= 12
    missing = [
        f"{m} {r.path}" for m, r in mutating if not _depends_on(r, require_privileged)
    ]
    assert missing == []


def test_read_only_status_post_stays_open():
    status = [r for r in _api_routes() if r.path == "/api/v1/ara/atx/status"]
    assert status and not _depends_on(status[0], require_privileged)


def test_viewer_gets_403_on_risk_assess():
    """The report's step 5: a viewer starts an assessment."""
    app = create_app()
    app.dependency_overrides[get_current_user] = lambda: User(
        user_id="v", email="v@example.com", display_name="Viewer", groups=[]
    )
    with patch(
        "app.services.risk_service.RiskService.start_assessment",
        side_effect=AssertionError("must not run"),
        create=True,
    ):
        resp = TestClient(app).post(
            "/api/v1/ara/risk/assess", json={"application_id": "APP-1001"}
        )
    assert resp.status_code == 403

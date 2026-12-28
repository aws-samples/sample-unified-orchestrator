# Security

> **This project is sample/educational code and is NOT intended for production use
> without additional security hardening.** It deploys real infrastructure; treat it as a
> reference implementation, not a production-ready system.

## Trust Model

- **Authentication/authorization**: AWS Cognito with OIDC/PKCE, JWT validation, and group-based
  personas. Dev-mode auth bypass is gated on `APP_ENV == "development"` and must never be enabled
  in a deployed environment.
- **Untrusted input**: The analysis engine runs tooling (`git`, ATX CLI) against externally
  submitted repositories. Repository URLs, branches, and repo-derived content (e.g. Mermaid
  diagrams) are treated as untrusted and validated/sanitized before use.
- **Secrets**: Externalized to AWS Secrets Manager and referenced by ARN. No secret values are
  committed. Example ARNs use the placeholder account `123456789012`.

## Security Advisories

### GitHub token disclosure to a user-supplied host

**Affected:** `main` up to and including commit `91a87a67` (the repository has no releases).
**Severity:** High (CVSS 3.1 7.1, `AV:N/AC:L/PR:L/UI:N/S:U/C:H/I:L/A:N`), CWE-522.

Two defects together let any signed-in user, including a `viewer` with no groups, obtain the
deployment's `GITHUB_TOKEN` (the secret referenced by `github_token_secret_arn`):

1. Routes that write data only required a signed-in user. A viewer could upload an
   "Application Metadata" note (`POST /api/v1/notes/upload`), which overwrites the `SCM_URLS`
   of any application, and could then start a risk assessment (`POST /api/v1/ara/risk/assess`).
2. Before cloning, the risk-assessment path accepted any URL that contained the text
   `github.com` anywhere, and put the token into the clone URL. A URL such as
   `https://attacker.example/git/github.com/org/repo.git` therefore sent the token to the
   attacker's host.

**Fix:**

- Every route that writes data or starts work now requires the `privileged` persona
  (`require_privileged`). This covers note upload and delete, the PAM sync, and the analysis
  engine's risk-assessment, ATX, transformation and wave-pattern routes. `POST
  /api/v1/ara/atx/status` only reads and stays open to viewers.
- Every clone path validates the repository URL with `validate_repo_url`, which compares the
  parsed hostname exactly against an allow-list and rejects URLs with credentials or a port.
- `GITHUB_TOKEN` is only ever sent to `github.com`. It is no longer put in the clone URL (or
  stored in `.git/config`). It is passed to git through the environment as
  `http.https://github.com/.extraheader`, which git only sends to `https://github.com/`. Other
  allow-listed hosts (GitLab, Bitbucket, Azure DevOps) are cloned anonymously.
- SSH (`git@...`) repository URLs are no longer accepted on the risk-assessment path; use
  `https://`.

**Operator action:** if your deployment ran an affected version and any user without the
`privileged` persona could sign in, **rotate the GitHub token** in Secrets Manager (revoke the
old token in GitHub first), then restart the analysis-engine services so they pick up the new
value. Also review the `scm_urls` of your applications for hosts other than your expected Git
providers, and the GitHub audit log for unexpected use of the old token.

## Production Considerations

The items below were raised in the security review and have been addressed. A small number of
dependency CVEs remain open because their fixes require breaking upstream upgrades — these are
called out explicitly and enforced continuously via the CI dependency scan.

1. **Third-party dependency CVEs** — frontend high-severity `xlsx` replaced with `exceljs`;
   `npm audit fix` applied; `werkzeug>=3.0.6`, `python-jose==3.4.0`, `requests==2.33.0`,
   `python-dotenv==1.2.2`, and patched `starlette` pinned. A `dependency-scan` CI job
   (`pip-audit` + `npm audit`) gates future regressions. **Remaining (upstream-blocked):**
   - `starlette` CVEs fixed only in 0.47+/1.x require a FastAPI major upgrade (current 0.115.x
     caps `starlette<0.42`).
   - `pyasn1` patched build (0.6.4) is unreachable while `python-jose` caps it at 0.4.x.
   - `ecdsa` PYSEC-2026-1325 has no fixed upstream release.
   - Frontend `react-router`/monaco-bundled `dompurify` fixes require breaking major bumps.
2. **Duplicate frontend lockfiles** — `pnpm-lock.yaml` removed; project standardizes on npm.
3. **Wildcard CORS** — `cors_origins` default changed from `"*"` to empty; per-env values set to
   the specific frontend origin (placeholder for nprd/trn/prod).
4. **IAM least privilege** — `transform-custom:*` scoped to the five execute-transformation
   actions matching the AWS managed policy `AWSTransformCustomExecuteTransformations`
   (`Resource="*"` retained; the service does not support resource-level ARNs).
5. **S3 hardening** — versioning, access logging, and public-access block enabled on asset buckets.
6. **ALB/TLS** — HTTPS listener uses `ELBSecurityPolicy-TLS13-1-2-2021-06`, HTTP→HTTPS redirect,
   and `enable_deletion_protection` (true in prod).
7. **ECS observability** — Container Insights enabled; `executeCommand` logging to a CMK-encrypted
   CloudWatch log group.
8. **PII in logs** — application logs use opaque `user_id`/`sub` instead of email; the pre-auth
   Lambda logs only trigger source, pool ID, and `sub`.
9. **ECR image tags** — `image_tag_mutability = "IMMUTABLE"`; deploy by digest.

## Reporting

Report suspected vulnerabilities to the maintainers through your internal security channel rather
than filing a public issue.

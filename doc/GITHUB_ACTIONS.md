# GitHub Actions

Workflows verify source quality, installed release artifacts and security separately. Local gates remain required; CI adds reproducibility and platform coverage.

| Workflow | File | Triggers and purpose |
| --- | --- | --- |
| Quality | `.github/workflows/quality.yml` | Every PR, main push and manual dispatch; no path filters; stable `quality` gate |
| Release validation | `.github/workflows/ci.yml` | Matching PRs, `v*` tags, manual dispatch and publication gate; installed wheel/sdist and platform/browser tests |
| Release security | `.github/workflows/security.yml` | Matching pushes/PRs/tags and manual; secrets baseline; publication also requires dependency audit |
| Dependency audit | `.github/workflows/dependencies.yml` | Dependency/lockfile/workflow changes, manual and publication gate; locked production dependency audit |
| Publish release assets | `.github/workflows/release.yml` | Published GitHub release or explicit manual dispatch; Quality, full validation and security must pass before building/uploading assets, SBOM and provenance |
| Dependabot | `.github/dependabot.yml` | Monthly grouped runtime/development dependency and Action updates; vulnerability alerts/security updates remain enabled independently |

## Quality

Ubuntu/Python 3.12/Poetry 2.2+ run `poetry sync`, all-file Pre-commit, full pytest, `poetry check` and `poetry build`. Ruff, formatting and Mypy run through Pre-commit. Documentation PRs also receive the stable `quality` status. Configure it as a required branch check at the actual publication repository; workflow presence does not configure protection.

Symlink escape tests skip locally when link creation lacks filesystem permissions.
Other creation errors remain failures. The Linux Quality job sets
`DAGOBERD_REQUIRE_SYMLINKS=1`, which requires those security tests to execute
and fails if link creation is denied. Ordinary report-artifact checks run
independently of symlink permissions.

## Staged release validation

| Event | Installed artifact checks | Windows full suite | Chromium |
| --- | --- | --- | --- |
| Main push | Quality only | No | No |
| Developer PR, `v*` tag, manual, publication gate | Linux/macOS/Windows and wheel 3.14 | Yes | Yes |
| Dependabot PR | Linux | No | No |
| Dependabot PR with `ready-for-merge` | Full matrix | Yes | Yes |

Path filters cover the validation workflow, metadata, lockfile, source and tests. Documentation alone does not start this additional matrix. A manual validation runs the full matrix; it does not publish. Dependabot PR label changes also reevaluate the `ready-for-merge` tier. Main pushes do not repeat the artifact matrix already exercised on PRs.

Installed tests cover metadata, CLI/MCP, initialization/migrations, scoped imports, reports and encrypted backups without real bank/model/SMTP access. The activated browser suite covers the GUI, including language behavior. Source tests alone do not establish artifact isolation.

## Security and publication

All Actions use verified full commit SHAs with version comments. Dependabot maintains them. Checkout does not retain credentials. Verification workflows have read-only contents permission, jobs have explicit timeouts and only the publication job receives write/OIDC/attestation permissions. Release tags enter shell commands through environment variables.

Release security checks tracked sources against `.secrets.baseline`. The separate Dependency audit exports locked production requirements and runs pip-audit when dependency metadata, the lockfile or its workflow changes. Manual security runs, version tags and publication run both checks independently, so a scanner failure cannot suppress the dependency audit. There is no scheduled Actions scan on unchanged code. Dependabot vulnerability alerts and automated security updates provide ongoing monitoring; these repository settings must be verified separately from the versioned configuration.

Preserve baseline assessments when updating line numbers or renamed environment-variable references. Pre-commit runs the same pinned scanner so findings and stale line numbers are caught before a push. Review and stage any baseline updates, then rerun:

```bash
poetry run pre-commit run detect-secrets --all-files
```

The equivalent standalone scanner command is:

```bash
git ls-files -z | xargs -0 detect-secrets-hook --baseline .secrets.baseline --exclude-files '(^|/)(tests|doc|dist|poetry.lock)'
```

Install `detect-secrets==1.5.0` in a separate tooling environment. Review any findings and baseline changes; do not accept new findings blindly. The baseline itself is included in source-scan triggers. CodeQL is not configured. Verify available scanning, push protection, Dependabot and branch protection at the target repository; these files do not prove activation. Security reports use public GitHub Issues and the security form, without private reporting channels.

Publishing first calls the reusable Quality, full Release validation and Release security workflows for the same event commit. The artifact job requires all three to succeed, including the independent dependency audit. It then creates packages, SBOM and provenance. A published-release event already makes the GitHub release entry visible; this gate protects asset publication, not creation of the release entry. Complete manual acceptance before publishing that entry. Only a published-release event uploads artifacts to that release; manual dispatch runs generation/attestation without that upload. Neither ordinary pushes nor verification workflows publish release assets. Both release creation and manual publishing workflow execution require an explicit instruction.

Each workflow has a distinct concurrency prefix, including when called from the publication workflow, to avoid cancellation between reusable checks. New pushes cancel obsolete runs of that workflow. Changes to triggers/jobs must preserve the unfiltered Quality check, deliberate validation tiers, publication gates, least privilege, secrets/dependency checks and the [Runbook release acceptance](RUNBOOK.md#14-manual-release-acceptance).

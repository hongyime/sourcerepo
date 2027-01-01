# STATE

**Updated:** 2026-12-31 SGT
**Branch:** `main`

## VERIFIED

- Fleet sync reliability/security repair complete: 18 findings implemented,
  committed (`b01008a`), pushed, live dispatch run `43558817027` passed
  (configure-repo-settings, propagate-secrets, force-sync-general-config).
- 2026-11-14: `docs/skills-manifest.md` names `hongyime/theprawnskills` as the
  single skills home; repo-reconcile auto-merges its additive-only PR.
- 2026-12-30 P0 containment: sync-repo-settings schedule + propagate-secrets
  job, `summary.yml` + SYNC_ITEMS entry, and `publish_template_repo.ps1`
  removed; workflow disabled manually on GitHub. Do not re-enable unasked.
- 2026-12-30: repo renamed to `hongyime/theprawnsource` (public); internal
  `hongyime/sourcerepo` references updated; embedded template skeleton deleted
  (live template: `hongyime/theprawntemplate`).
- 2026-12-30: factory gate packs/scripts/rules + registry factory tiers landed,
  tagged `v1.0.0` + rolling `v1` on `4213ad3`; full test discover and
  shellcheck passed at that commit.
- 2026-12-30: this STATE reformat, `.github/workflows/ci.yml` (push `main`
  + PR, ast-grep + shellcheck + unittest), and reusable workflows
  `reusable-ui.yml` (impeccable 4.9.0 + Playwright), `reusable-ci.yml`
  (gitleaks/conflict/large-file/test-detect/anti-weakening/strict/green),
  `reusable-approve-green.yml` (maintainer green promotion) added;
  tagged `v1.0.1` (anti-weakening binary-file fix `v1.0.2`), rolling `v1` moved to match.

## INFERRED

- Caller repos adopt reusable workflows only when they add a caller job;
  nothing propagates while sync stays disabled.

## PENDING

- Template upgrade (`hongyime/theprawntemplate`) to consume the factory packs
  and reusable workflows.
- Downstream marker migration: opt-in Wave 0 repo-sync.py (owned-strict only, dry-run default) rolling out in waves; v1.0.12 adds default_branch/max_file_mb inputs for master + legacy-asset repos (Wave 2B/2C). v1.0.13 adds skip_tests input; ticketremaster-b skip_tests true. Sidecar applied 23/24 Wave 3 (smucourses protected-branch PR route); v1.0.14 fixes anti-weakening sidecar exemption. Bare `sourcerepo` mentions outside the three managed markers remain.

## BLOCKED

- `sync-repo-settings.yml` stays disabled (manual, 2026-12-30 containment);
  downstream propagation is blocked until Bryan re-enables it.

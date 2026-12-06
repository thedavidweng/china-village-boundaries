# Static repository maintenance

Repository data and application files are edited manually. No generation job runs.
`Workflow lint` (jactionlint, default profile) runs on pull requests and pushes to
`main` and is the only required status check, so `main` needs no required review.
Dependabot keeps the GitHub Actions pins current with a 7-day cooldown, and the
shared auto-merge workflow merges its PRs once checks pass.

The Codeberg mirror runs on branch/tag push, daily at 12:37 UTC (Dependabot merges
made with `GITHUB_TOKEN` do not trigger push workflows), or workflow_dispatch. Mirror writes
are serialized and never cancel an in-progress sync. GitHub token permission is
contents:read and checkout credentials are not persisted. CODEBERG_TOKEN needs
write permission for the target repository on Codeberg. The action force-syncs
remote branches and tags; it uses its own Codeberg credentials.

Manual sync: `gh workflow run mirror.yml --repo thedavidweng/china-village-boundaries --ref main`.
Inspect the result with `gh run list --repo thedavidweng/china-village-boundaries --workflow mirror.yml`.
For local validation run `jactionlint --profile default .github/workflows/*.yml`.

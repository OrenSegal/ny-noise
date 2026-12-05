# CLAUDE.md

Rules for an agent that works in this repository. Each rule names the failure that it prevents.

## Gates

CI (`.github/workflows/ci.yml`, jobs `pipeline` and `web`) runs these commands. Run them in this order.

```bash
pip install -r requirements.lock
(cd web && npm ci)
(cd web && npx --no-install tsc -b)
pytest -q
(cd web && npm run check && SKIP_TILES=1 npm run build)
```

- Run all gates before each commit and push. Do not merge while CI is red or running.
- Run `npm ci` in `web/` first. Without it, `npx --no-install tsc -b` uses a different TypeScript or fails.
- Set `SKIP_TILES=1` for the build. Without it, the build downloads the building footprints of all of New York City.
- `.claude/hooks/fast-gates.sh` runs the `fast` command of `.brigade/config.yaml` (the TypeScript type check) before `git commit` and `git push`. It blocks the command when the check fails. It does not run pytest or the web build (`verify`). Run them yourself.
- Change gate commands in `.brigade/config.yaml` only.
- CI runs no Python lint or type check, and no oxlint. Do not add a check to the hook that CI does not run.

Reason: the record is clean, and these rules keep it clean. Measured with `gh api` on 2026-12-05: in the last 87 workflow runs, 0 `ci` runs failed (the 8 failures were Dependabot npm update jobs), and 0 of 11 merged PRs had a red or running check at merge.

## Numbers in documents

Each number in a doc, CHANGELOG or commit message must come from a file or a command run in the session. Put the file path or the command next to the number. `python -m nynoise.readme` writes the `<!-- results:... -->` blocks of `Readme.md`. Do not edit these blocks by hand.

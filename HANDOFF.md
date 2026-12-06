# Handoff: ota-watch

## What this is
Every federal Other Transaction (OT) record in FPDS, a weekly site that picks out a few new awards, and the full record set on Hugging Face.

- Code: https://github.com/abigailhaddad/ota-watch (README: links and where each part of the pipeline lives)
- Data: https://huggingface.co/datasets/abigailhaddad/ota-watch (the dataset card has the columns and known limits)
- Site: https://ota-watch.abigailhaddad.com

## What runs on its own
`.github/workflows/weekly.yml` runs daily (the schedule is at the top of the file). It reads new records from FPDS, builds the weekly issue on Mondays (the only step that calls Claude), commits the data to `main`, deploys the site to Cloudflare Pages and updates the Hugging Face dataset. `tests.yml` runs the tests on pull requests and pushes to `main`.

## Secrets and variables
Repository secrets: `HF_TOKEN` (write access to the dataset), `ANTHROPIC_API_KEY` (Monday issue), `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` (site deploy), `BUTTONDOWN_API_KEY` (the Monday email), and optionally `PREVIEW_TO` (test copy of an example draft). Variables, all optional: `ANTHROPIC_WORKSPACE_ID`, `CLOUDFLARE_PROJECT` (default `ota-watch`) and `SEND_ENABLED` (`true` makes the Monday run send the email; otherwise it saves a Buttondown draft). The weekly workflow's header comment lists the same names.

## If you take it over
- Owner names are in `ota_watch/config.py`; each can be set with an environment variable (`OTA_GITHUB_REPO`, `OTA_HF_REPO`, `OTA_SITE_URL`). The README also links the current owner's site, dataset and issues page. To find everything: `grep -rn abigailhaddad --exclude-dir=.git .`
- Create: a Hugging Face dataset and token, a Cloudflare Pages project (default name `ota-watch`) with your domain, and the secrets above.
- A new empty dataset: the daily publish is written to create it. That path is tested only against fakes. It then holds only the last 400 days (`LOOKBACK_DAYS` in `ota_watch/collect.py`). For older records, run the backfill in the README ("Running locally").
- The weekly issue needs an earlier issue to measure from. For the very first one, see the docstring at the top of `ota_watch/digest.py`.

## When it breaks
- Failed runs show in the Actions tab, and the workflow's notify job opens an issue (or comments on the open one) for a failed or cancelled run.
- Rerun by hand from the Actions tab (Run workflow). Tick "Build this week's issue" to build one on a day that isn't Monday.
- A failed step doesn't undo the data commit. Rerunning redoes the deploy and the publish.
- The "Commit data" step pushes straight to `main`, so branch protection would stop it.

## What it costs
Only the Monday issue calls an LLM (`ota_watch/digest.py`; the model defaults to `claude-opus-5-5`, set `OTA_MODEL` to change it). Each issue file in `data/issues/` records its input and output tokens under `usage`. The issue makes three calls: the picks, then a short opening on what the week's new agreements are for (`ota_watch/opening.py`), which code checks sentence by sentence and leaves out if any check fails; its result and tokens are under `opening`; then the email subject for the top pick (`ota_watch/subject.py`, `claude-haiku-5-5`, not changed by `OTA_MODEL`), checked in code, with the top headline shortened at a word as the fallback; its result and tokens are under `subject`. `uv run python -m ota_watch.opening data/issues/<date>.json` prints an opening for an existing issue, and `uv run python -m ota_watch.subject data/issues/<date>.json` a subject; neither writes anything. Since the 2026-12-05 rule (topic-mail 0.6.0) a model call that fails after its retries holds the week's email (an opening the checks reject, or a subject option turned down, does not): a failed picks call stops the build (no issue file); a failed opening or subject call, or no `ANTHROPIC_API_KEY`, is recorded under `llm` in the issue file (the page still uses the fallbacks), and `ota_watch/newsletter.py` then saves a draft instead of sending and exits 3, so the run fails and notify opens an issue. To send that week after all, delete the issue file and rerun the workflow with `digest: true`.

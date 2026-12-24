# Cost Check Pro: GitHub App setup

Milestone 1 is deployed: `lesspertoken.com/api/pro/webhook` receives GitHub App
events, scans a PR's changed files with the same engine as the free check, and
posts a check run that separates findings **introduced by the PR** from ones
already in the touched files. Nothing is stored; file contents are read once
to build the report.

## One-time setup (owner only, ~10 minutes)

1. **Create the app**: GitHub → Settings → Developer settings → GitHub Apps →
   New GitHub App.
   - Name: `LLM Cost Check Pro` (must be globally unique; add a suffix if taken)
   - Homepage URL: `https://lesspertoken.com/check/`
   - Webhook URL: `https://lesspertoken.com/api/pro/webhook`
   - Webhook secret: any long random string (this becomes `PRO_WEBHOOK_SECRET`)
   - Permissions:
     - **Checks**: Read & write
     - **Contents**: Read-only
     - **Pull requests**: Read-only
   - Subscribe to events: **Pull request**
   - Where can this app be installed: any account (or restrict while testing)
2. **Generate a private key** on the app page (Generate a private key → `.pem`
   downloads). This becomes `PRO_PRIVATE_KEY`, the whole PEM file including the
   BEGIN/END lines.
3. **Add the three repo secrets** (this repo → Settings → Secrets and
   variables → Actions):
   - `PRO_APP_ID` — the numeric App ID from the app page
   - `PRO_PRIVATE_KEY` — the whole PEM contents
   - `PRO_WEBHOOK_SECRET` — the webhook secret from step 1
   CI pushes them to the Worker on the next deploy (see `update.yml`), the same
   pattern as `STATS_KEY`.
4. **Install the app** on the account/org whose repos should get check runs.
5. **Verify**: open any PR. Within a minute the PR gets a
   "LLM cost check (LessPerToken)" check run. `GET /api/pro/webhook` returns
   `{"ok":true,"app":"configured"}` once the secrets have shipped.

## What runs where

- `pro/scan-core.js` — the analysis core, extracted from `static/llm-check.js`.
  Change finding logic in the browser script, then mirror it here (keep one
  source of truth per change).
- `pro/github-app.js` — webhook handler: signature verification (HMAC
  SHA-256), RS256 installation token via Web Crypto, PR file list + contents,
  scan, diff-scoped findings, check run with up to 50 annotations.
- `worker.js` routes `POST /api/pro/webhook` (and a GET for health).

## Not in Milestone 1 (planned)

- Cost limit per repo → failing check run (merge blocking)
- Slack alerts + weekly reports
- Stripe billing; until then the app runs for every installation

# Deploy Synergy DRS

This document is the production runbook. For application structure and request
flows, read the [project guide](PROJECT_GUIDE.md). For dataset licensing and
lineage, read [data provenance](datasets/DATA_PROVENANCE.md).

Use one **Render Free web service** for the website and API, and **Neon Free
PostgreSQL** for accounts and prediction history. Users open one HTTPS address.
The frontend calls `/api` on that same address, so you do not need a separate
static site, API URL, or cross-origin configuration.

## 1. Check it on your computer

Install Python 3.11 and Git. In PowerShell, open the project folder and run:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
.venv\Scripts\python.exe -m backend.verify_release
.venv\Scripts\python.exe -m unittest discover -s tests -v
.venv\Scripts\python.exe -m backend.app
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000). On macOS/Linux, use
`.venv/bin/python` in place of `.venv\Scripts\python.exe`. The local server
uses `backend/instance/accounts.sqlite3` unless you set
`SYNERGY_DATABASE_PATH` (absolute path recommended) or `DATABASE_URL`.
The release smoke test uses a temporary database and won't touch your accounts.
The account suite skips PostgreSQL when `SYNERGY_TEST_POSTGRES_URL` is unset.

Before continuing, confirm `git status --short` contains only the changes you
intend to deploy. A successful test run does not make unreviewed files safe to
publish.

For a real-browser check, install `playwright` and `cryptography` in the same
environment, run `python -m playwright install chromium`, then
`python -m tests.browser_smoke`. Use the environment's Python for each command.

## 2. Upload the code to GitHub

If you already have a Render service with live SQLite data, disable automatic
deploys and Blueprint auto-sync before pushing changes. Follow the migration
section before switching its database.

1. Create an empty **private** GitHub repository if you do not have one.
   Render can access it after you connect GitHub. This checkout uses
   `deployment` for the private release repository; `origin` is the original
   public project and must not receive new private work.
2. Run `git status --short` and review your changes. **Never upload** databases
   and their journal files, backups, `.env` files, passwords, database URLs,
   tokens, private keys, or virtual environments. The ignore rules cover
   common filenames but do not remove anything already tracked.
3. Keep the checked-in model bundle and manifest in `backend/models/`, the
   contents of `frontend/`, and the required files in `datasets/`.
   Ranking needs the raw assay CSVs and cell profiles at runtime. If you plan
   to make the repository public, check the redistribution terms of the
   research datasets listed in `datasets/DATA_PROVENANCE.md`.
4. When the files are ready, run:

   ```powershell
   git add -u
   # Add only the new application, asset, test and deployment files you reviewed.
   git diff --cached --stat
   git commit -m "Prepare Synergy DRS for production"
   git push deployment HEAD:main
   ```

   If this checkout has no `deployment` remote, first run
   `git remote add deployment https://github.com/YOUR-NAME/YOUR-PRIVATE-REPO.git`,
   replacing the placeholders. The command above sends your current branch
   to the deployment repository's `main`. If a secret was ever committed, rotate
   it before publishing.

## 3. Create the free services

Keep the source repository private. The original GitHub remote was already
public when inspected; do not push new private work there. Use a private
repository or have its owner make it private before uploading this release.

1. Sign in to Neon and select **Free**, with no card, trial, or paid upgrade.
   Create a project and use its PostgreSQL connection string with
   `sslmode=verify-full` (or `require` with channel binding). Keep the database
   in a region near the web service. Never paste the URL into chat or Git.
2. Back up and migrate existing accounts using section 4 before enabling
   public traffic. Tests must use a disposable Neon branch/database or the
   isolated schemas created by `SYNERGY_TEST_POSTGRES_URL`, not production
   account tables.
3. In Render select **New > Blueprint** and connect the private repository and
   branch containing `render.yaml`. Supply the Neon URL as secret
   `DATABASE_URL`. Review that the web service is **Free ($0)** and that there
   is **no Render database, paid disk, paid workspace, or other resource**.
   The Blueprint generates the application secret and disables automatic
   deploys. For later releases use **Manual Deploy > Deploy latest commit**.
4. Do not add a payment method or enable automatic upgrades. If the account
   requires payment verification, stop and investigate a genuinely free host.

The checked-in Blueprint contains only a free web service. It deliberately
does not create Render PostgreSQL, whose free tier expires after 30 days.

**If you need to keep existing accounts:** Follow section 4 first. You can
then create a **New > Web Service** manually, or update the existing service,
using the settings below and the imported Neon database. Leave **Root Directory** blank so
Render sees the entire repository. Use Python as the runtime:

| Render setting | Value |
| --- | --- |
| Build command | `python -m pip install --upgrade pip setuptools && pip install -r backend/requirements.txt && python -m backend.verify_release` |
| Instance type | **Free**, 512 MB |
| Start command | `gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 2 --timeout 120 backend.wsgi:app` |
| Health check path | `/health` |
| Auto-deploy | Off during setup and migration |

Set these in **Environment**. The Blueprint already sets them:

| Variable | Value |
| --- | --- |
| `SYNERGY_ENV` | `production` |
| `PYTHON_VERSION` | `3.11.18` |
| `DATABASE_URL` | Neon PostgreSQL URL over TLS; store only in Render secrets |
| `SYNERGY_SECRET_KEY` | Random secret of at least 32 characters; generate with a password manager |
| `SYNERGY_PROXY_HOPS` | `1` for Render's HTTPS proxy; for another host, match the trusted proxy configuration |
| `SYNERGY_PG_PRIVATE_NETWORK` | **Unset** for Neon; do not use Render-private defaults |
| `OMP_NUM_THREADS`, `OPENBLAS_NUM_THREADS`, `MKL_NUM_THREADS` | `1` each |

Render provides `PORT`. Don't set `SYNERGY_DATABASE_PATH` on a service that
uses PostgreSQL. The app requires TLS by default on external connections.
Use `sslmode=verify-full` for Neon's publicly trusted certificate and set
`sslrootcert=/etc/ssl/certs/ca-certificates.crt` in the Render database URL.
The binary PostgreSQL driver's default CA location may not match the host's
system certificate bundle. Keep certificate verification enabled when fixing
this; do not downgrade to unverified TLS.
The built-in Render HTTPS endpoint is the public address for both the
frontend and backend. See [Render Blueprint settings](https://render.com/docs/blueprint-spec)
and [Neon connection security](https://neon.com/docs/connect/connect-securely).

### Linux and memory verification

Install the exact runtime dependencies on Linux/Python 3.11, then run
`python -m backend.verify_release`, the unit suite, and
`python -m backend.verify_memory` in a container with `--memory=512m
--memory-swap=512m`. The memory probe reports startup, model loading,
dashboard, predictions and repeated maximum-size rankings, including Linux
RSS, high-water memory, cgroup memory and OOM counters. It uses a temporary
test database and refuses a process peak above 420 MiB, leaving headroom for
Gunicorn and account operations. Test actual Gunicorn HTTP startup with a
disposable PostgreSQL database as well. A Windows test run does not establish
Linux or 512 MB feasibility. Do not claim this check passed without its output.
The `.gitattributes` rule preserves original assay CSV bytes: the model bundle
checks their exact hashes, so automatic line-ending conversion breaks rankings.

`Dockerfile.verify` and the manual **Verify free Linux deployment** GitHub
Actions workflow automate these checks, using a disposable PostgreSQL container
and a 512 MiB application container with swap disabled. They also exercise
production Gunicorn, secure-cookie responses, account isolation, invalid input,
and history persistence after a server restart. The workflow has no push trigger,
does not upload artifacts or caches, and is limited to 20 minutes. Run it only
after confirming included Actions allowance and blocked paid usage on the
repository owner's account; a private repository's Actions are not unlimited.

### Free limits (checked November 19, 2026)

- [Render Free](https://render.com/docs/free): 512 MB web instance, 750 running
  hours per workspace per month; sleep after 15 idle minutes, with wake-up
  typically about a minute. No persistent disk or interactive shell. Free
  rollbacks cover only two previous deploys. Observe the dashboard's current
  bandwidth and build-minute allowances. With no payment method, exceeding
  allowances suspends service or builds instead of charging a card.
- [Neon Free](https://neon.com/docs/introduction/plans): 100 CU-hours per
  project monthly, 1 GB storage per project (20 GB account total), 5 GB public
  transfer per project, scale to zero after 5 idle minutes, one manual snapshot,
  and instant restore up to six hours/1 GB of changes. These limits can change;
  check account eligibility and the plan before provisioning.
- No artificial keep-alive traffic. The first visitor after sleep may wait;
  account/history data lives in Neon and survives web restarts.

## 4. Back up and migrate existing accounts

If users already have data, take a snapshot **before** changing the web
service or its disk. Stop the local server. For a running Render service, use
[maintenance mode](https://render.com/docs/maintenance-mode), wait for
in-flight requests to finish, and stop any other writers. If the database is
on Render, use the live instance's shell and
[transfer the snapshot with SCP](https://render.com/docs/disks#transferring-files).
Avoid deleting the service or detaching its disk before you have a verified
backup stored separately.

For a database on your Windows computer, run this from the project root:

```powershell
$backupDir = Join-Path $env:LOCALAPPDATA 'SynergyDRS-Backups'
New-Item -ItemType Directory -Force $backupDir | Out-Null
$backupFile = Join-Path $backupDir ("accounts-" + (Get-Date -Format 'yyyyMMdd-HHmmss') + ".sqlite3")
.venv\Scripts\python.exe -m backend.db_admin backup "$backupFile" --source backend/instance/accounts.sqlite3
```

Use the real source path if different. When running the same command on a
Render service, use `python` and the mounted database path, for example
`/var/data/accounts.sqlite3`. If the old deployment does not yet include
`backend.db_admin`, use the standard library in its live Shell:

```bash
export SYNERGY_BACKUP=$(mktemp /var/data/accounts-export-XXXXXX.sqlite3)
python - <<'PY'
import os, sqlite3
from contextlib import closing
with closing(sqlite3.connect("file:/var/data/accounts.sqlite3?mode=ro", uri=True)) as source:
    with closing(sqlite3.connect(os.environ["SYNERGY_BACKUP"])) as backup:
        source.backup(backup)
        assert backup.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        assert backup.execute("PRAGMA foreign_key_check").fetchone() is None
print(os.environ["SYNERGY_BACKUP"])
PY
```

Keep backups private and encrypted, away from the Git repository and the
web service. SQLite's backup command captures a consistent snapshot, even if
the source uses a write-ahead log. It refuses to overwrite an existing backup.

1. Create a Neon Free PostgreSQL database with no account data. Use its TLS
   connection URL and leave `SYNERGY_PG_PRIVATE_NETWORK` unset. Transfer the
   backup only over a secure channel; never attach it to an issue or push it
   to GitHub. Keep the verified original backup on your computer.
2. With the private SQLite backup accessible, set the URL for that shell
   and run the migration. In PowerShell, this prompts for it without echoing
   it to the terminal:

   ```powershell
   $env:DATABASE_URL = [System.Net.NetworkCredential]::new('', (Read-Host 'PostgreSQL external URL' -AsSecureString)).Password
   .venv\Scripts\python.exe -m backend.db_admin migrate --source "$backupFile"
   Remove-Item Env:DATABASE_URL
   ```

   The command compares the copied values and prints counts of accounts,
   predictions, and comparisons after success. It refuses a database that already
   contains accounts or history. It keeps the original SQLite data, account IDs,
   password hashes, history IDs and timestamps, and saved comparison snapshots.
   Older SQLite backups without the comparison table import with zero comparisons.
   Previous sessions aren't copied, so people log in again. Old prediction rows
   without model metadata show no model.
   If it fails, keep the original service and backup. Fix the cause before
   retrying. Do not merge two live databases with this command.
3. Set the web service's `DATABASE_URL` to the **Neon TLS** URL of that same
   database. Remove `SYNERGY_DATABASE_PATH` if set, then deploy. Clear temporary
   credentials from local shells. Keep the old backup and check existing logins and
   history. After traffic resumes, new history is in PostgreSQL. Switching
   the web service back to the old SQLite snapshot would hide any new writes.

### SQLite on a separately funded persistent host

This option is outside the ₹0 Render deployment. Use one web instance with a [persistent disk](https://render.com/docs/disks)
mounted at `/var/data`. Set `SYNERGY_PERSISTENT_DIR=/var/data` and
`SYNERGY_DATABASE_PATH=/var/data/accounts.sqlite3`, and remove `DATABASE_URL`.
The app checks that the configured directory is a separate mount and the file
is below it. Deploying with the existing database adds columns without
deleting old data. SQLite survives redeploys when the same disk is reattached;
it does not follow a new service or a new disk automatically. Recover from
a separate backup if the original disk is lost. Use PostgreSQL if you want to
replace or scale the web service independently of its storage.

### Backups after launch

Neon Free's short restore window and single snapshot are not a long-term
backup. Use the free PostgreSQL client `pg_dump` to create a logical export
on your own computer. Prompt for the Neon URL without echoing it, as in the
migration example, and run `pg_dump --dbname="$env:DATABASE_URL" --format=custom
--file="$backupDir\neon-YYYYMMDD.dump"`. Keep the export private,
encrypted, and outside Git. Clear the environment variable afterward.
Use `pg_restore --no-owner --no-acl` into a **new disposable database**, then
verify account, prediction, and comparison counts, login, and both kinds of
history before relying on the backup. Never restore over live data.
See [Neon export instructions](https://neon.com/docs/import/import-data-with-pg-dump).
For SQLite, use the snapshot command above and test a copy using
`SYNERGY_DATABASE_PATH`. Deleting the database, disk, or their backups can
still destroy data; a hosting plan alone is not a permanent backup.

## 5. Verify the public site and a redeploy

1. Open the service's HTTPS address on a laptop and a phone on a different
   connection. Open `/health` on the same host. It should return
   `"status":"ready"` with the model release ID.
2. In a private browser window, choose **Skip for now**, pick a suggested
   example and run a prediction. The result should appear after the two-second
   wait. Open the combination rankings and check that they return results.
3. Create a test account with a long passphrase and verify its history is
   empty. Run a signed-in prediction, open **History**, and note the score,
   cell line and time. Log out and log in, then confirm the same history
   reappears. A second account should start with an empty history.
4. Start a manual redeploy of the same commit. After it is live, sign in from
   another browser or device and confirm the old prediction is still present.
   Keep the same PostgreSQL database or attached disk during this check.
5. With a release test account, run two comparison cards and confirm prediction
   history has the same count. Save, reopen, and check the displayed release and
   scores. Confirm another account has an empty saved-comparison list.

| Problem | What to check |
| --- | --- |
| Build fails or health isn't ready | Check Render logs, the Python version, and all checked-in model/data files. Confirm the service can reach its database and that the database user can create or upgrade tables. |
| Site can't be reached | Use the Render HTTPS address. Check the Gunicorn command binds to `0.0.0.0:$PORT`. |
| Login works on Windows but fails on Render | Check `SYNERGY_SECRET_KEY`, the HTTPS address and proxy settings. Make sure the frontend is served from the same URL as the API and your browser allows site cookies. |
| Old accounts or history are missing | Check the service points to the exact database you migrated. Check the verified backup before changing database settings again. |
| `429 Too Many Requests` | Wait for the period in `Retry-After`. If unrelated networks consistently share one limit, check the Render edge client-IP configuration. |
| Drug name search fails | Use a suggested drug or its SMILES. Resolving typed names uses PubChem and depends on that service being reachable. |

Production has no password reset or MFA workflow. Keep your password in a
password manager. Use Render monitoring for memory, errors, and unusual
signup or login traffic; shared networks can hit the same request limits.

## 6. Rollback and incident notes

- Roll back application code by manually deploying the last known-good commit;
  do not point it at an incompatible or older database snapshot.
- When rolling back the comparison release, keep the same database and its
  additive `comparison_history` table. Earlier code can continue using existing
  accounts and prediction history. Reinstalling the comparison release makes
  saved comparisons visible again.
- A database rollback can discard predictions written after the snapshot. Put
  the site in maintenance mode and preserve the current database before any
  restore decision.
- If `/health` fails, check model/data files and database connectivity before
  routing traffic to the service.
- If credentials may have leaked, rotate them in Render and anywhere else they
  were reused. Removing a secret from Git history does not revoke it.
- Record the deployed commit, release ID from `/health`, database resource, and
  restore point for every production release.

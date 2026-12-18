# Uploading PEEK v1.14

Extract `PEEK v1.14.zip`. Upload or copy the contents of the `PEEK v1.14` folder to
the existing application's project root. `app.py`, `requirements.txt`, `Dockerfile`,
`fly.toml`, `templates/` and `static/` must remain together at that root.
Include every file in `static/reference/`, including the local fonts and artwork.
Do not upload the ZIP itself as an application file or nest the extracted folder
inside another app folder.

The included Dockerfile and Fly configuration match the original project.
The Dockerfile uses Python 3.11 and serves Flask through Gunicorn on port 8080.
`fly.toml` targets the existing `peek-host` application. Its hostname and the
existing domain/analytics configuration are retained.

Keep the existing `SESSION_SECRET` configured in the host's secrets. It is not
included in this ZIP. Keep the host's other existing environment settings.

For Fly, deploy from the extracted application root using `fly deploy` after
reviewing the target app. This package does not perform deployment automatically.
After deployment, check `/`, `/home`, `/silent-mutations`, `/primer-design`,
`/sequence-visualizer`, `/about`, a design submission and the local fonts/artwork
on the production HTTPS domain.

## Accounts and the database (new in v1.14, live since 2026-12-17)

v1.14 adds sign-in, a saved-work library, share links, history and password
reset (`models.py`, `auth.py`, `library.py`, `history.py`, `mailer.py`,
`peek_platform.py`).

### How updates reach the site

Changing the `main` branch of the host repository (`nkura-arch/PEEK-Host`)
deploys the site automatically in about two minutes, through the "Fly Deploy"
GitHub Action. The action needs the repository secret `FLY_API_TOKEN`, a Fly
deploy token for `peek-host` (`fly tokens create deploy -a peek-host`). Without
it every run fails with "no access token available". If the action is ever
broken, deploy by hand from a clean copy of the code:
`fly deploy --remote-only -a peek-host`.

### Going live (done on 2026-12-17, kept for reference)

On the live site the database is a SQLite file, `/data/peek.db`, on a Fly
storage volume. A volume survives deploys and restarts; the app's own folder
does not. `fly.toml` already mounts a volume named `peek_data` at `/data` and
sets `PEEK_DATA_DIR=/data`, `PEEK_HTTPS=1` and `PEEK_BASE_URL`.

1. **Done on 2026-12-17.** Fly is closing its Chicago region (`ord`), so the
   machine was moved to Ashburn (`iad`) and a 1 GB volume `peek_data` was
   created there and attached at `/data`. `fly.toml` now says
   `primary_region = 'iad'`. Nothing to create.
2. **Deploy** (push to the host repository as usual, or `fly deploy`). The site
   is unavailable for a short moment while the machine restarts with the volume.
   That now happens on every deploy, because a volume belongs to one machine.
3. **Check**: `fly volumes list -a peek-host` shows the volume attached. Then on
   the site: create an account, run a tool, look at History, save a result.
   Deploy once more (any small change) and confirm the account and saved result
   are still there.

Things that follow from using a volume:

- **Keep it to one machine.** Do not run `fly scale count 2`: a second machine
  would get its own empty database. If PEEK ever needs more than one machine,
  switch to a hosted Postgres: set the `DATABASE_URL` secret and add
  `psycopg2-binary` to `requirements.txt`. No other code change is needed.
- **Backups.** There are two kinds, both automatic:
  1. *Fly volume snapshots.* Fly copies the whole volume once a day and keeps
     each copy for 30 days (`fly volumes snapshots list <volume id>`). This
     covers losing the volume. A snapshot can miss the most recent hours.
  2. *Daily copies made by PEEK* (`backups.py`). On the first visit of each
     day (UTC) the site saves a checked copy of the database to
     `/data/backups/peek-YYYY-MM-DD.db` and keeps the newest 14. This covers a
     bad update or a damaged file. It is on the same volume, so it does not
     cover losing the volume. Set `PEEK_BACKUPS=0` to switch it off.

  Both live at Fly. A copy kept somewhere else is not set up.

  **To restore a daily copy** (everything saved after that copy is lost):
  1. `fly ssh console -a peek-host`
  2. `ls -l /data/backups` and pick a day.
  3. `cp /data/peek.db /data/peek-broken.db` (keep the current file, just in case)
  4. `rm -f /data/peek.db-wal /data/peek.db-shm`
  5. `cp /data/backups/peek-YYYY-MM-DD.db /data/peek.db`
  6. `exit`, then `fly apps restart peek-host` and check the site.

  **To restore a Fly snapshot** (if the volume itself is lost):
  `fly volumes create peek_data --snapshot-id <snapshot id> -r iad -a peek-host`,
  remove the old volume, and deploy.
- **`SESSION_SECRET`.** Keep the existing secret. If it is ever missing, the app
  generates one and keeps it on the volume, so people stay signed in across
  deploys either way.
- Locally nothing changes: without `PEEK_DATA_DIR` the database stays in
  `instance/peek.db`, which is never uploaded (`.dockerignore`).

### Other notes

- "Forgot password" emails a reset link. Sending goes through Resend
  (resend.com), set up on 2026-12-17. The Fly secrets `SMTP_HOST`
  (`smtp.resend.com`), `SMTP_PORT` (`465`), `SMTP_USER` (`resend`),
  `SMTP_PASSWORD` (a Resend API key with sending access) and `MAIL_FROM`
  (`PEEK <noreply@peekbiology.com>`) are set; see `mailer.py`. If any of them
  is missing, no reset email is sent on a public server.
- Resend needs four DNS records on peekbiology.com, kept at Porkbun: CNAME
  `rsend` and `send`, TXT `resend._domainkey` and TXT `_dmarc`. Removing them
  stops email sending. The Porkbun forwarding for contact@peekbiology.com is
  separate (the MX records and the root SPF record); it only receives mail.
- The database has five tables: `users` (logins; passwords are stored only as
  hashes), `saved_items` (library), `collaborators`, `comments`, and
  `run_history` (each signed-in user's last 100 runs with the primers they
  produced, shown on the History page). Tables are created automatically at
  startup.
- Not built yet: email verification at sign-up, sign-in rate limiting,
  database migrations.

Read `VALIDATION.txt` for the final local checks of the original v1.13. Docker was
unavailable locally, so the container was first run on Fly itself. Checked on
the live site on 2026-12-17: pages, a primer design run, a silent mutation run,
the database file on the volume surviving redeploys, and a test email accepted
by Resend. Not yet checked there: creating an account and a reset email
arriving in a real inbox.

The tools drawer starts closed on each page. Existing scripts retain browser
inputs and results between tool visits. Localhost does not load GoatCounter.

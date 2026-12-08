# Morning delivery: setup

`tripwire daily` runs after `tripwire run` and is a dry run unless you pass a flag. It takes a
snapshot of today's scores, compares it with yesterday's (rebuilt point-in-time if missing),
stores the changes for the dashboard, and builds one alert payload that feeds every channel.

| Channel | Flag | Needs | What it does |
|---|---|---|---|
| Slack digest + cards | `--send-slack` | `SLACK_WEBHOOK_URL` | Top 10, new since yesterday, counts by tier and signal type, the non-US watchlist; one card per new or rising A / B firm (buyer title only, never a name) |
| HubSpot free CRM | `--hubspot-live` | `HUBSPOT_TOKEN` | Find-or-create the company, add a note (why now, signals, sources) and a follow-up task (the draft opener). Companies, notes and tasks only |
| Instantly-ready CSV | always (file) | nothing | `data/exports/instantly_<config>.csv`: buyers with drafts; the email column is empty because tripwire never stores emails. Nothing is uploaded |
| Email digest | `--email` | `SMTP_USER`, `SMTP_APP_PASSWORD`, `DIGEST_EMAIL_TO` | The digest as plain text to your own address only (refused for any other address) |

## Slack (5 minutes)
1. Go to https://api.slack.com/apps, **Create New App** > **From scratch**, name it `tripwire`, pick your workspace.
2. **Incoming Webhooks** > turn on > **Add New Webhook to Workspace** > choose the channel (a private one is a good start).
3. Copy the URL (`https://hooks.slack.com/services/...`) into `.env` as `SLACK_WEBHOOK_URL=`.
4. Try it: `uv run tripwire daily --config <name> --send-slack --cards 2`.

## HubSpot (optional, 5 minutes)
1. HubSpot > Settings > Integrations > **Private Apps** > Create a private app.
2. Scopes: `crm.objects.companies.read`, `crm.objects.companies.write`. Notes and tasks are created
   on companies with the same app (no contact scopes are needed or used).
3. Copy the access token into `.env` as `HUBSPOT_TOKEN=`. Dry run first, then `--hubspot-live`.

## Email digest to yourself (optional)
1. Gmail: Google account > Security > 2-Step Verification on > **App passwords** > create one.
2. `.env`: `SMTP_USER=you@gmail.com`, `SMTP_APP_PASSWORD=<the 16 characters>`,
   `DIGEST_EMAIL_TO=you@gmail.com` (must be the same address).

## Every weekday at 7am
- **Public example config (GitHub Actions):** `.github/workflows/daily.yml`. In the repo, Settings >
  Secrets and variables > Actions, add `SEC_USER_AGENT_EMAIL`, `ANTHROPIC_API_KEY` and (optional)
  `SLACK_WEBHOOK_URL`. The cron is UTC: 12:00 UTC is 7:00 ET in winter and 8:00 ET in summer.
  Run it once by hand from the Actions tab (**Run workflow**).
- **Private config (your machine only):** set `TRIPWIRE_PRIVATE_CONFIG=<name>` in `.env`, then
  `crontab -e` and add `0 7 * * 1-5 /full/path/to/tripwire/scripts/daily_local.sh`. Logs go to
  `data/logs/` (gitignored). The private config is never uploaded to GitHub.

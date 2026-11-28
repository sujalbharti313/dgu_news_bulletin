# AI//CAMPUS monitoring, alerts and failure recovery (Stage 4.5)

Everything here runs on services the project already uses (GitHub Actions on this public repository, the
Vercel API, Supabase Free). Nothing needs a PC to be switched on, and nothing new costs money or needs a card.

## 1. Architecture

```
GitHub Actions (free, public repo)
 ├─ AI//CAMPUS pipeline   daily 06:00 IST  → writes one job record per stage run in Supabase (ingestion_jobs)
 ├─ AI//CAMPUS live checks Monday 12:00 IST → deep integration checks (DB, Gemini, Gmail, API, site, security)
 └─ AI//CAMPUS monitor    every 6 h + after every pipeline run   (NEW, read-only)
       ├─ reads Supabase: job records, editions, cleanup jobs, Gemini usage, DB size and connections
       ├─ calls the website and API from outside (with retries)
       ├─ asks GitHub: is the schedule enabled, did it start, did the last run fail / time out / get cancelled?
       └─ opens, reminds or closes GitHub issues labelled `monitoring-alert`  → GitHub emails the owner

Admin website /admin/monitoring  (NEW, admin sign-in required, read-only)
       └─ GET /api/v1/admin/monitoring/status → the same database checks, shown as a page
```

The monitor does not rely on a workflow reporting its own success. A schedule that never starts, a run that is
killed by its time limit, or a job left `running` by a dead worker shows up as a missing, stale or stuck record.

No database migration was needed: every stage already records its runs (`ingestion_jobs`: type, status, start,
end, attempts, safe error line, counts), editions and cleanup jobs have their own state, and Gemini usage is in
`ai_usage_daily`. The monitor stores nothing; alert state lives in the GitHub issues themselves.

## 2. Health endpoints

| Endpoint | Public | What it proves |
|---|---|---|
| `GET /api/v1/health/live` | yes | Liveness: the API process answers. Touches nothing else (not the database, not Gemini, not Gmail). |
| `GET /api/v1/health` | yes | Readiness: the API can run `SELECT 1` on its database. 503 if not. Shows only `ok`/`unavailable`. |
| `GET /api/v1/admin/monitoring/status` | **no** (editorial admin) | Full status report; `Cache-Control: no-store`; read-only. |

Gemini and Gmail are deliberately not part of readiness: when they fail the site still serves published editions.

## 3. Schedules (UTC and India time)

| Workflow | Cron (UTC) | India (IST = UTC+5:30) | Time limit |
|---|---|---|---|
| Pipeline (full) | `30 0 * * *` | daily 06:00 | 90 min |
| Pipeline (edition retry only) | `30 9 * * 1` | Monday 15:00 | 90 min |
| Live checks | `30 6 * * 1` | Monday 12:00 | 15 min |
| Monitor | `45 23,5,11,17 * * *` + after each pipeline run | 05:15, 11:15, 17:15, 23:15 | 10 min |

GitHub often starts scheduled runs late (observed 8 to 21 hours in November 2026). Week and due-time logic is done
in Python with Asia/Kolkata (`backend/config/edition.toml`), never from cron times. Each workflow has a
`concurrency` group, so two runs of the same workflow never overlap; inside the database each stage also allows
only one running job at a time (a unique index), so a manual run during a scheduled run is skipped, not doubled.

## 4. Pipeline execution tracking and job states

| Stage | Job type in `ingestion_jobs` | Notes |
|---|---|---|
| News collection (RSS/Atom) | `source_fetch` (one per feed) | One feed failing never stops the others |
| TLDR newsletter (Gmail) | `newsletter_import` | Refused sign-in = exit code 4, red run |
| Processing, dedup, clustering | `story_processing` | |
| AI analysis | `summarisation` | Per-story attempts and retry delay |
| Embeddings, semantic verification, ranking | `verification` | Same inputs update the same ranking row |
| Weekly edition generation | `edition_generation` | Edition row has its own status and attempt counter |
| Cleanup | `cleanup` + `cleanup_jobs` | Own retry/backoff; published data protected by DB triggers |

States shown on /admin/monitoring: **Pending**, **Running**, **Completed**, **Failed**, **Cancelled**, **Skipped**
and **Needs action** (RECOVERY_REQUIRED: a sign-in/configuration failure, or a job still "running" more than
120 minutes after it started, i.e. its worker is gone). A job is never shown as completed because it stopped
updating. Each failure is put in a category: sign-in refused, free quota used up, rate limited, interrupted,
timed out, database problem, network/provider error, configuration problem, source problem, unknown.

## 5. Retry policy and recovery

| Where | Retries | Backoff | Never retried |
|---|---|---|---|
| Feeds (HTTP) | bounded per request | exponential + jitter | 4xx other than 429 |
| Gemini requests | `AI_MAX_RETRIES` per request | exponential + jitter, honours `retryDelay` / Retry-After | invalid key, invalid request; daily-quota 429 stops all runs until the reset |
| Stories (analysis/ranking) | `AI_MAX_ATTEMPTS_PER_STORY` | `AI_RETRY_DELAY_MINUTES` | after the limit: manual `--retry-failed` |
| Database connect (NEW) | `DB_CONNECT_RETRIES=3` in workflows (0 on the API) | 1 s, 2 s, 4 s × jitter 0.5-1.5 | wrong password, unknown database/role |
| Pipeline step exit 3 (NEW) | once, after ~60 s | — | exit 1 (partial), 2 (configuration), 4 (Gmail sign-in) |
| Edition generation | `max_attempts = 4` | `retry_backoff_minutes = 60` | — |
| Cleanup job | `max_retries = 5` | 60 min × 2^(n-1) | — |
| Monitor HTTP checks (NEW) | 3 attempts | 5 s, 10 s × jitter | 4xx |

Recovery after an interruption (server restart, cancelled or timed-out run, dropped connection): the next run's
stale-job sweep marks the abandoned job `failed` ("Abandoned ..."), never `succeeded`, and the stage redoes the
work. Duplicates are prevented by existing database constraints: one staged item per canonical URL, one story
cluster id, one embedding per story, one ranking row per run key, one edition per week, one cleanup
job per edition, publication only from an approved revision. Publication and approval are never automatic, and
cleanup re-validates the publication before every deletion, so no recovery step can publish or delete by itself.

If a step's earlier job is still marked `running` when the one-time retry starts, the stage's database lock makes
the retry skip safely (no duplicate work); the next daily run recovers it.

## 6. Alerts

Delivered as GitHub issues in this repository, label `monitoring-alert`. GitHub emails the repository owner about
new issues (the owner watches their own repository by default) and the HIGH/CRITICAL ones also @mention the owner.

| Severity | Meaning | Examples | Sent? | Reminder while open |
|---|---|---|---|---|
| CRITICAL | Site or whole system down | website or API not answering, API cannot reach DB, database unreachable, schedule disabled | issue | every 12 h |
| HIGH | Weekly edition at risk or a person must act | Gmail sign-in refused, edition not generated by Wednesday or failed, stage failed twice in a row or for a sign-in/config reason, stuck job, schedule not starting for 48 h, all feeds failed, DB at 90% | issue | every 24 h |
| MEDIUM | Failure the system normally retries itself | one stage failure, a failed/cancelled/timed-out run, Gemini daily quota used up, cleanup failed, live checks failed, DB at 70% | issue | every 72 h |
| LOW | Information | one feed failing 3+ runs, Gemini near the app's daily cap, many Gemini 503s, run close to its time limit, edition waiting for review | **no** (run summary and /admin/monitoring only) | — |

- **De-duplication:** one open issue per problem key; a second is never opened.
- **Cooldown:** see table; a rise in severity comments immediately and renames the issue.
- **Recovery:** the issue is closed automatically with a "Recovered" comment when its check passes. It is not
  closed when that check could not run (for example the database was unreachable).
- **Budget:** at most 5 new issues and 5 comments per monitor run; extra ones wait for the next run.
- **Abuse protection:** only the workflow (with its built-in `GITHUB_TOKEN`) can create alerts; no API endpoint
  sends notifications; only issues created by `github-actions[bot]` with the label are ever changed.
- **Fallback:** if the monitor cannot create issues, its run turns red, and GitHub's normal "Run failed" email
  reaches the owner. Failed pipeline and live-check runs also still email the owner as before.

To check your notifications are on: GitHub → the repository → **Watch** should be "All Activity" (or at least
"Issues"), and GitHub → Settings → Notifications → **Email** enabled.

## 7. What the administrator does for each alert

| Alert | Do this |
|---|---|
| Website / API not responding | Vercel → project → Deployments: latest must be Ready; Logs for errors; "Redeploy" the last good one. |
| API cannot reach the database / database unreachable | Supabase dashboard: if the project is paused, click **Restore**; check `DATABASE_URL` in Vercel and GitHub secrets. |
| Schedule disabled / not starting | GitHub → Actions → AI//CAMPUS pipeline → **Enable workflow**, then **Run workflow**. |
| Gmail sign-in refused | On the PC: `python -m scripts.gmail_oauth`, then update the `GMAIL_REFRESH_TOKEN` secret (HANDOVER_GUIDE.md). |
| Stage failed | Open the run link, read the red step. If it says sign-in/API key: renew it. Otherwise wait for the next run. |
| Run failed / timed out / cancelled | Open the run; click **Re-run jobs** (every stage is safe to re-run). |
| Stuck job | Nothing to undo; the next run marks it abandoned and redoes the work. |
| No edition / edition failed | /admin → **Generate last week's edition**, or the edition's **Regenerate**. |
| Gemini quota used up | Nothing; it resets at midnight Pacific (13:30 IST). If daily: lower `AI_MAX_STORIES_PER_RUN`. |
| Cleanup failed | /admin/cleanup → **Retry**. Published editions are never deleted. |
| Database size | Supabase → Reports → Database; lower retention days in `backend/config/retention.toml`. |

## 8. How to safely re-run a failed job

- **News stages (collection → ranking):** GitHub → Actions → **AI//CAMPUS pipeline** → **Run workflow**
  (steps = all). Each stage skips work already done.
- **Edition only:** the same, with steps = edition, or /admin → Generate.
- **Cleanup only:** steps = cleanup, or /admin/cleanup → Retry.
- **Monitor now:** GitHub → Actions → **AI//CAMPUS monitor** → Run workflow (untick "deliver" for a dry run).

## 9. How to identify a stuck job

/admin/monitoring shows "Needs action" on a job still running 120+ minutes after it started, and the monitor
opens a HIGH "a run is stuck" alert. In GitHub, a pipeline run still "in progress" after 2 hours is also an alert
(the workflow's own limit is 90 minutes).

## 10. Free-tier usage

| Service | Monitored automatically | Only by hand (where) | Limit that matters |
|---|---|---|---|
| Gemini | requests, tokens, rate-limited and failed requests per model per day (`ai_usage_daily`), quota-exhausted flag; app cap `AI_REQUESTS_PER_DAY=200` | Google AI Studio → usage | Google does not expose remaining free quota; the app stops at its own cap and at Google's first daily-quota 429 |
| Supabase | database size vs 500 MB, connections vs `max_connections`, connection/query failures | Supabase → Reports / Usage (egress, auth users) | Free: 500 MB database; project pauses after 7 days without activity (daily pipeline prevents it) |
| GitHub Actions | run status, conclusion, duration, schedule state | Settings → Billing (not needed) | Public repository: standard runners are free with no minute limit; schedules stop after 60 days without repository activity |
| Vercel | API/site answering, API readiness | Vercel → Usage, Logs (Hobby keeps runtime logs 1 hour) | Hobby: personal/non-commercial use; function and bandwidth allowances shown in the dashboard |

## 11. Retention of monitoring data

- Job records: `ingestion_jobs` older than `INGESTION_JOB_RETENTION_DAYS` (90) are purged by the existing
  ingestion retention, always keeping each source's latest success. This is separate from news cleanup (Stage 3.6
  never deletes job records or audit logs).
- The monitor writes nothing to the database. Alert history is the GitHub issues (closed issues stay as history).
- GitHub keeps Actions run logs for 90 days by default.

## 12. Security

- Public endpoints expose only `status`, `version` and `database: ok|unavailable`.
- The monitoring endpoint needs an active editorial admin (Supabase sign-in), is not in the public API schema,
  is `no-store`, and is read-only (405 for POST/PUT/DELETE). It has no retry or cleanup buttons; re-runs use the
  existing protected actions.
- Error lines are the stages' own safe summaries, redacted again: connection strings, bearer tokens, JWTs, Google
  API keys, OAuth secrets/tokens, Supabase secret keys, GitHub tokens and email addresses are removed. The same
  redaction now applies to every backend log line.
- The repository is public, so alert issues are public: they hold titles, safe error lines, times and instructions
  only.

## 13. Limitations

- If GitHub Actions itself is down, neither the pipeline nor the monitor runs; nothing free outside GitHub watches
  GitHub. The weekly edition review in /admin is the human backstop.
- GitHub scheduled runs can be delayed for hours or skipped under load; thresholds are set to avoid false alarms
  (48 hours for "not running"), so detection of a stopped schedule takes up to ~2 days.
- Email delivery depends on the owner's GitHub notification settings.
- Vercel usage and remaining Gemini quota cannot be read automatically for free.

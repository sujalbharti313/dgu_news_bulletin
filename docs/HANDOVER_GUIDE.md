# AI//CAMPUS: what to do when something stops working

This page is for the person looking after AI//CAMPUS. You do not need to know programming. Everything runs by
itself on free services; your weekly job is only to **review and publish the edition**.

## Every week (Monday)

1. On Monday the system prepares last week's edition (Monday to Sunday). It may appear a few hours late.
2. Open the website's **/admin** page, sign in with the editor account, open the new edition.
3. Read it. Edit anything wrong, then **Approve** and **Publish**. Nothing is ever published without you.

### Weekly timeline (India time)

| When | What happens by itself |
|---|---|
| Monday 00:00 to Sunday 23:59 | News is collected for that week (RSS feeds, arXiv, TLDR AI newsletter) |
| Every day, from 06:00 | Collection, AI analysis and ranking. GitHub often starts this run several hours late; that is normal |
| Monday from 06:00 | Last week's edition draft is prepared (retry at 15:00). If the free AI allowance has not finished the week's analysis, it waits, and the draft appears by Wednesday at the latest, marked for extra checking |
| After you publish | Old working data for that week is cleaned up after a waiting period. Published editions are never deleted |

### Before you press Approve (checklist)

1. Every story has a headline, summary, "why it matters" and a working **source link** to the original article.
   Click two or three links.
2. Nothing in a summary goes beyond what the linked article says. If unsure, edit the sentence or remove the story.
3. The mix is right for students. The system allows at most 5 stories of one kind (for example 5 research papers),
   so a week can come out with only 5 stories. Use **Add a story from this week’s ranking** to add eligible stories if
   the week had important news that was left out.
4. Remove anything off-topic, promotional or older than the week.
5. Approve, then Publish. If you edit after approving, approve again: approval is tied to the exact version.

## How you find out about a problem

- **Alert issues (new):** a watchdog checks the system every 6 hours. When something needs you, GitHub emails you
  about a new issue in the repository titled like "[HIGH] Gmail sign-in is being refused". The issue says what
  happened, whether the system retries by itself and **what to do**. It closes itself once the problem is fixed.
  You get at most one reminder a day for the same problem.
- **Failed runs:** GitHub also emails the owner with the subject "Run failed: AI//CAMPUS ...". Open the email and
  click **View workflow run**. The red line tells you which part failed. Match it below.
- **Status page:** sign in to **/admin** and click **System status** to see every part of the system at a glance.

Make sure GitHub emails reach you: on the repository page, **Watch** should be set to "All Activity".

## Problems and fixes

**"ACTION NEEDED: Google refused the Gmail sign-in" (Gmail stopped working)**
The TLDR AI newsletter can no longer be read. The rest of the news still arrives, so there is no hurry.
1. On the project computer open PowerShell, then type each line and press Enter:
   `cd $HOME\Documents\dgu_news_bulletin\backend` then `.venv\Scripts\Activate` then
   `$t = (python -m scripts.gmail_oauth)[-1]`
2. A browser opens. Sign in as **ainewsdgu@gmail.com**. If Google warns "not verified", click Advanced, then
   Continue. Allow access.
3. Back in PowerShell type `$t | Set-Clipboard`.
4. On github.com open the repository → **Settings → Secrets and variables → Actions** → `GMAIL_REFRESH_TOKEN` →
   **Update** → paste (Ctrl+V) → Update secret. Also open `backend\.env` in Notepad and replace the value after
   `GMAIL_REFRESH_TOKEN=` with the same text.
5. GitHub → **Actions → AI//CAMPUS live checks → Run workflow**. The Gmail lines should say PASS.

**The website shows "could not load" or is empty**
1. Open `https://<api-address>/api/v1/health`. If it says `"database":"ok"` wait 5 minutes and reload the website.
2. If it does not open, or says "degraded": open supabase.com, sign in, open the project. If it says **Paused**,
   click **Restore** and wait 2 minutes.
3. Still broken: Vercel → the project → **Deployments** → pick the last one marked Ready that worked →
   **⋯ → Promote to Production**.

**"Weekly edition generation failed" or no new edition on Monday**
Usually the free AI allowance was used up. Wait until the next day; it retries by itself. To try at once: GitHub →
**Actions → AI//CAMPUS pipeline → Run workflow** → choose `edition` → Run.

**"The scheduled workflow is disabled" email from GitHub**
GitHub pauses schedules after 60 days without changes. GitHub → **Actions** → AI//CAMPUS pipeline → **Enable
workflow**. Do the same for "AI//CAMPUS live checks".

**Cannot sign in to /admin**
There is no "forgot password" button. Supabase → **Authentication → Users** → the editor account → **Send password
recovery**, or ask the technical contact to reset it.

## Never do these

- Never share passwords, keys or tokens in chat, email or screenshots.
- Never turn on billing or "upgrade" on Vercel, Supabase, Google or GitHub. Everything is meant to stay free.
- Never delete the Supabase project or the GitHub repository.

Technical details: `docs/DEPLOYMENT.md`.

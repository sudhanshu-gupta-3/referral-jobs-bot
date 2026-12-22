# Referral Jobs Bot

Watches AI-training / remote expert job platforms and posts each **new** job to your
Telegram channel with your referral link. Runs free on GitHub Actions every ~10 minutes.

| Platform | How it's read | Jobs seen at build time |
|---|---|---|
| Mercor | public listings API | ~380 |
| micro1 | public job-portal API | ~400 |
| Alignerr | alignerr.com/jobs pages | ~60+ |
| Outlier | featured roles on outlier.ai (full list needs login) | ~5 |
| Mindrift | roles listed on mindrift.ai/apply (in-person NYC/LA studies filtered out) | ~22, 2 remote |
| Braintrust | app.usebraintrust.com/jobs pages (software/data/design jobs at companies) | ~170 |

**Pinned invite post:** platforms without public job posts (DataAnnotation, Handshake AI,
Turing, Crossing Hurdles, Deccan Experts) plus every platform's `invite_link` go into one "join with my referral links"
message. The bot posts and pins it, then re-posts and re-pins it every 7 days.
`python bot.py --invite-now` posts it immediately.

The bot never logs in anywhere. Your referral code is part of the link you paste into
`config.yaml`; you get it once by logging in to each platform yourself.
To add one later, write a `fetch_<name>()` in `sources.py` and add it to `SOURCES` and `config.yaml`.

## Setup (one time, ~15 min)

### 1. Telegram
1. In Telegram, open **@BotFather** → `/newbot` → copy the **bot token**.
2. Create your **channel** (public, e.g. `@ai_jobs_referrals`).
3. Channel → Admins → add your bot as admin with **Post messages** and **Pin messages** permission.
4. Your chat id is the channel username, e.g. `@ai_jobs_referrals`.

### 2. Referral links (`config.yaml`)
For each platform, open any job, click **Refer / Share**, copy the link, and put it in
`job_link` with the job id replaced by `{id}`. Example for Mercor:

```
https://work.mercor.com/jobs/list_AAAB...?referralCode=abc123   (what you copied)
https://work.mercor.com/jobs/{id}?referralCode=abc123            (what you paste)
```

If a platform only gives a single "invite a friend" link, put it in `invite_link`
instead; it will be shown under each job. Anything still containing `PASTE` is ignored.
Also set `message_footer` to your channel name (or delete the line), and fill the
`invite_post.links` (DataAnnotation, Handshake AI, Turing, Crossing Hurdles, Deccan Experts)
with your invite links.

### 3. GitHub
1. Create a **public** repo (public repos get unlimited free Actions minutes; a private
   one at every 10 minutes would use more than the 2,000 free minutes/month).
   Only referral links and job ids are in the repo; the bot token stays secret.
2. Push this folder to it.
3. Repo → Settings → Secrets and variables → Actions → **New repository secret**:
   - `TELEGRAM_BOT_TOKEN` = token from BotFather
   - `TELEGRAM_CHAT_ID` = `@your_channel`
4. Repo → Actions → **Post new jobs** → **Run workflow** once.
   The first run only *remembers* the ~850 existing jobs (so your channel isn't flooded);
   from then on, every new job gets posted.

## Local commands
```
pip install -r requirements.txt
python bot.py --dry-run      # see what would be posted
python bot.py --test         # with env vars set: posts 1 sample job per platform to the channel
```

## Settings worth knowing
- `include_keywords` - only post jobs whose TITLE has one of these words (set to AI, LLM, SE, data, annotation, generalist roles). Whole-word match.
- `exclude_keywords` - never post jobs whose title has these (removes mechanical/electrical engineers, medical coders).
- `max_posts_per_run` - cap per run; extra jobs go out on the next run.
- `encouragement_messages` - nudge lines added to each post (one per job, rotating).
- `growth_posts` - weekly "Top 5 highest-paying roles" post, a "share this channel" reminder (with Share button), and rotating "finish your application today" motivation posts every 2 days.
- `show_spots_left_below` - show "Only N spots left" when the platform reports it (Mercor).
- If a platform changes its website, its fetch fails or returns 0 jobs: that platform is
  skipped and the others keep working. Check the Actions log.
- GitHub turns off scheduled workflows in repos with no activity for 60 days. The bot's own
  "Update seen jobs" commits normally count, but if it stops, re-enable it in the Actions tab.

# TLU Schedule Bot for Telegram

A Telegram bot for students of Thuy Loi University. It reads the student portal
([sinhvien1.tlu.edu.vn](https://sinhvien1.tlu.edu.vn)) and sends you your **class timetable, exams,
tuition and grades**. Everything runs on free services (GitHub Actions, cron-job.org and a Cloudflare
Worker), so you don't need a server.

The bot calls the portal's JSON API directly (the same requests the website makes). It doesn't need a
browser, and a run takes a few seconds.

## Features

### Morning message

Every morning the bot sends the schedule for **today**. If it runs from 12:00 noon onward, it sends
**tomorrow's** schedule instead.

| What | When |
|---|---|
| 🖼️ **Weekly timetable image**: Monday to Sunday as columns, periods 1 to 15 as rows. Each cell shows the course and room, and the target day's column is highlighted | Every day |
| ☀️ **Day schedule**: time, periods, course, room and lecturer, or a "day off" message | Every day |
| 🚨 **New, changed or removed exams**, compared with what was reported last time | As soon as the portal publishes them |
| ⏰ **Exam reminder** for the next day | One day before |
| 📝 **Upcoming exams list** | Mondays |
| 💰 **Tuition still owed** | When the amount changes, plus a reminder every Monday while you still owe money |

If the portal is down, the bot sends the schedule saved from the last successful run and says so in
the message, and the backup time tries again later. Errors are reported to the same chat with a link to
the run log. When the portal works again, send `/lichhoc` to get the fresh schedule right away.

### Commands

Send these to the bot at any time. It replies "⏳" right away and sends the result **30 to 60 seconds**
later.

| Command | Reply |
|---|---|
| `/lichhoc` | Sends the morning message again, for **today**, with fresh data from the portal: the weekly timetable image, today's schedule and any new exams or tuition changes. `/lichhoc mai` sends **tomorrow's**. Useful when the morning run hit a portal outage. It always sends, even if today was already sent, and it saves the state like the morning run, so the backup time won't send again and exam or tuition alerts aren't repeated |
| `/tracuudiem` | A **grade table image**: cumulative GPA (4-point and 10-point), credits earned and failed courses still owed, then one table per semester (newest first) with the semester GPA and each course's credits, coursework (QT), exam (Thi), final mark, letter grade and 4-point grade. Long lists are split into several images. GDTC and GDQP courses are greyed out because they don't count towards GPA |
| `/lichthi` | Every exam not yet taken, including ones with no date yet: date, time, room and candidate number |
| `/hocphi` | Tuition: total, paid, amount still owed and each unpaid item |
| `/help` | The list of commands |

The bot only answers the chat in `TELE_CHAT_ID`, so nobody else who finds your bot can see your data.

## How it fits together

```
 cron-job.org ──(05:00, 08:00)──▶ GitHub Actions: run_bot.yml ──▶ morning message
                                         ▲
 GitHub cron (07:47, 09:17, 11:17) ──────┘   backup if cron-job.org fails

 You type a command ──▶ Telegram ──webhook──▶ Cloudflare Worker ──▶ GitHub Actions ──▶ reply
                                                                      /lichhoc: run_bot.yml
                                                                      others:   tra_cuu_diem.yml
```

- **Morning message**: [cron-job.org](https://cron-job.org) starts the workflow at exact times, because
  GitHub's own schedule often runs hours late. GitHub's cron lines stay as a backup. The first run of the
  day that gets fresh data sends the message; later runs that day skip themselves, so you never get
  duplicates.
- **Commands**: Telegram sends each message straight to a small [Cloudflare Worker](worker/telegram_webhook.js),
  which starts the right workflow immediately. `/lichhoc` runs the morning message workflow itself.

## Setup

### 1. GitHub secrets

1. **Fork** this repository (or use your own copy of it).
2. **Create a Telegram bot** with [@BotFather](https://t.me/BotFather) (`/newbot`) and copy its token.
3. **Find your chat ID**: send `/start` to [@userinfobot](https://t.me/userinfobot) and copy the `Id` number.
4. In your repo, go to **Settings → Secrets and variables → Actions → New repository secret** and add:

   | Secret | Value |
   |---|---|
   | `TELE_BOT_TOKEN` | The bot token from BotFather |
   | `TELE_CHAT_ID` | Your chat ID |
   | `MSV` | Your student ID |
   | `PASS_TRUONG` | Your student portal password |

5. Open the **Actions** tab and enable workflows (forks have them disabled by default).
6. Test it: **Actions → Telegram Schedule Bot → Run workflow**.

### 2. GitHub token (used by cron-job.org and the Worker)

Create a **fine-grained personal access token** at
[github.com/settings/personal-access-tokens/new](https://github.com/settings/personal-access-tokens/new):

- **Repository access**: Only select repositories → your copy of this repo
- **Permissions → Actions**: Read and write

### 3. Morning message on time (cron-job.org)

On [cron-job.org](https://console.cron-job.org/jobs/create), create one job per time you want
(this repo uses **05:00** plus an **08:00** backup):

| Field | Value |
|---|---|
| URL | `https://api.github.com/repos/<owner>/bot-chat/actions/workflows/run_bot.yml/dispatches` |
| Schedule | Every day at the time you want |
| Advanced → Time zone | `Asia/Ho_Chi_Minh` (the default is UTC) |
| Advanced → Request method | `POST` |
| Advanced → Headers | `Authorization: Bearer <token>`<br>`Accept: application/vnd.github+json`<br>`Content-Type: application/json` |
| Advanced → Request body | `{"ref":"main","inputs":{"che_do":"auto","tu_dong":"true"}}` |

To add a backup time, select the job and use **Actions → Clone**, then change the time. The clone keeps
the headers, so you don't paste the token again. After a run, the job's **History** should show
**204**.

### 4. Fast commands (Cloudflare Worker)

1. In the [Cloudflare dashboard](https://dash.cloudflare.com/), go to **Workers & Pages → Create →
   Start with Hello World**, name it (for example `bot-lich-hoc`) and deploy.
2. **Edit code**, replace everything with [`worker/telegram_webhook.js`](worker/telegram_webhook.js) and
   click **Deploy**.
3. In the Worker's **Settings → Variables and Secrets**, add:

   | Name | Type | Value |
   |---|---|---|
   | `TELE_BOT_TOKEN` | Secret | The bot token from BotFather |
   | `GH_TOKEN` | Secret | The GitHub token from step 2 |
   | `TELE_CHAT_ID` | Text | Your chat ID |
   | `GH_REPO` | Text (optional) | `owner/repo` if this isn't `PhamKien206/bot-chat` |

4. Open `https://<worker-name>.<account>.workers.dev/setup` once. It should say
   "✅ Đã đặt webhook". This tells Telegram to send messages to the Worker and adds the commands to the
   bot's "/" menu. Open it again whenever you change the Worker code or the bot token.
5. Send `/tracuudiem` to your bot.

The Worker only accepts requests that carry a secret derived from your bot token, so nobody else can
trigger it.

## Changing the times

- **Morning message**: change the time of the jobs on cron-job.org (Asia/Ho_Chi_Minh time).
- **GitHub backup**: the `cron` lines in [`.github/workflows/run_bot.yml`](.github/workflows/run_bot.yml)
  are in **UTC** (Vietnam time = UTC + 7). For example, `'47 0 * * *'` is 07:47 in Vietnam.

The bot picks the target day from the time it actually runs: before 12:00 noon → **today**, from noon →
**tomorrow**. Keep in mind:

- **The portal is often down late at night and early in the morning.** That's why there are backup times.
- **GitHub's own schedule often starts late**, from minutes to many hours, and it is worst on the hour.

## Manual runs

**Actions → Telegram Schedule Bot → Run workflow** always sends, even if today was already sent:

| Input | Options |
|---|---|
| `che_do` (mode) | `auto`: Monday extras only on Mondays · `tuan`: force the Monday version · `ngay`: force the normal-day version |
| `tu_dong` | Leave off. When on, the run skips a day that was already sent (used by cron-job.org) |
| `ngay_bao` (target day) | `auto`: today before 12:00 noon, tomorrow from noon · `homnay`: today · `ngaymai`: tomorrow |

**Actions → Telegram Commands → Run workflow** answers one command (`tracuudiem`, `lichthi` or `hocphi`)
without going through Telegram.

## Running locally

```bash
pip install -r requirements.txt
export TELE_BOT_TOKEN=... TELE_CHAT_ID=... MSV=... PASS_TRUONG=...
python bot_telegram.py                  # morning message, auto mode and target day
python bot_telegram.py ngay ngaymai     # normal-day version, tomorrow's schedule
python bot_telegram.py chay tracuudiem  # answer one command now (also lichthi, hocphi, lichhoc)
```

`python bot_telegram.py lenh` listens for commands itself (long polling) instead of using the Worker.
It only works while no webhook is set: open `https://api.telegram.org/bot<TOKEN>/deleteWebhook` first,
and open the Worker's `/setup` again when you want the Worker back.

Optional environment variables:

- `BOT_STATE_DIR`: where state is stored (default `.bot_state`)
- `TLU_BASE_URL`: use a different portal URL (for testing)

## Files

```
bot_telegram.py                     The bot: portal API client, messages, timetable and grade images, Telegram sender
worker/telegram_webhook.js          Cloudflare Worker: receives Telegram commands and starts the right workflow
.github/workflows/run_bot.yml       Morning message (cron-job.org, GitHub cron backup, /lichhoc, manual runs)
.github/workflows/tra_cuu_diem.yml  Answers /tracuudiem, /lichthi and /hocphi (started by the Worker)
fonts/                              DejaVu Sans, so Vietnamese text renders correctly in the images
```

- **State between runs**: the last saved schedule, exams already reported, the last tuition amount and
  which days were already sent are kept in `.bot_state/`, saved and restored with `actions/cache`.
  Commands only read it, so they never overwrite the morning message's state.
- **SSL**: the portal's server doesn't send its intermediate certificate, so Python rejects the
  connection. Instead of turning off verification, the bot downloads the missing certificate from the
  address listed in the server's certificate, checks the whole chain against trusted root certificates,
  and only then connects. Your password never goes over an unverified connection.
- **Privacy**: GitHub Actions logs in a public repo are public. The bot never prints your password,
  grades or tuition amounts to the log; those only go to your Telegram chat.
- **Account safety**: on a wrong password, the bot stops immediately and does not retry, so your
  portal account won't get locked.

## Troubleshooting

| Problem | Fix |
|---|---|
| `Read timed out` / `HTTP 502` when logging in | The portal is down (common at night and early morning). The bot retries 5 times, and the backup time runs again later. |
| "Sai MSV hoặc mật khẩu" (wrong student ID or password) | Update the `PASS_TRUONG` secret. |
| No morning message, or it says the portal is down | Wait until the portal works again, then send `/lichhoc`. If nothing arrives at all, check the job's **History** on cron-job.org: 204 is OK; 401 or 404 means the GitHub token is wrong, expired or missing **Actions: Read and write**. Then check the **Actions** tab. |
| Commands get no reply at all | Open the Worker's `/setup` page again. Check that `TELE_BOT_TOKEN` and `TELE_CHAT_ID` in the Worker match the GitHub secrets. |
| "❌ Không gọi được GitHub (HTTP 401/404)" | The Worker's `GH_TOKEN` is wrong or expired. Make a new token and update it in the Worker (and on cron-job.org). |
| "⏳" arrives but no result | Look at the latest **Telegram Commands** run in the **Actions** tab. |
| `refusing to allow an OAuth App to ... update workflow` when pushing | Your GitHub CLI login is missing the `workflow` scope. Run `gh auth refresh -h github.com -s workflow`. |

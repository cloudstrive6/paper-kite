# paper-kite

Posts one finished vertical video per time slot, a film (90 to 595 seconds) or a Short (under 90), to YouTube, a Facebook Page, Instagram and TikTok, from
GitHub Actions. Everything that says whose channel it is lives in the repo secrets.

**Posting is off until the repo variable `PUBLISH_ENABLED` is exactly `yes`.** With it off, a run only says what it would do.

## How it works

- **Queue.** Each video is a draft release (`q-<id>`). Drafts and their files are only served to people who can push here,
  and Meta can still fetch the video through a signed link that dies within the hour, which an encrypted file could not
  offer. Titles, captions and checksums are encrypted (`item.enc`). Never publish these releases.
  A release's name is `hold`, `ready` or `used`. It turns to `used` before anything is sent.
- **Record.** `state.enc` is encrypted and saved before every step that anybody could see. (How far a Facebook upload got is only kept when a run ends normally; after a crash Facebook is asked.) If two runs overlap, the second
  one's save is refused and it stops before posting. Finished videos shrink to a few hashes after a day, then to their id.
- **Slots.** Local hours on chosen weekdays from `CONFIG` (0 is Monday), so clock changes are handled. Films go out at `slot_hours` on
  `slot_days`, Shorts at `short_hours` every day. A slot only takes its own kind (`kind` in the item), so neither can use up the other's. A slot can be claimed up to 3 hours late, by one
  item, which then has 3 hours of its own to go out everywhere.
- **No double posts.** The accounts are searched for the same words before every try, the first too, and an intent is
  saved. If the outcome is not known, the platform is asked. Each platform gets two tries per video, then stops and
  alerts, without touching the others. TikTok gets no second try once its poster has taken the post, whatever it reports.
- **After posting.** Each post is looked up. A Facebook reel is also opened logged out next to a reel known to be public;
  if ours says it is unavailable, twice, while the other one plays, Facebook posting stops until `resume-facebook` is
  run. A page that says neither only gives an alert.
- **Alerts** go to the Telegram bot in the secrets. They are kept in the record until
  sent, so a run that dies does not lose them. Without a bot, the run fails so that it is seen.

## Commands (Actions, publish, Run workflow)

`tick` (default), `dry-run`, `check` (read-only test of all logins), `status`, `init` (once, in a new repo with an empty
queue), `resume-facebook`, `repair` (see below), `catch-up` (posts the oldest video of the last 7 days on platforms where
it was never tried; pick one platform or all; one video per run; uncertain ones are never touched).

## Lost record

`state_missing`, or `record_behind` when an older `state.enc` was put back: nothing is posted. Best is to put back the
newest `state.enc` from the git history. An older one is only noticed if a whole video is missing from it, so never put one back without need. If that is not possible, delete a damaged file if there is one, run `repair`,
which counts every `used` release as posted for ever, keeps slots that have begun shut, and sends an alert with the ids it
added. Look whether each of those is on the accounts. A lost `STATE_KEY` also makes the
waiting items unreadable, so those must be queued again.

## Long films

- One file goes to all four, so it follows the tightest rules: under 595 seconds (TikTok's API stops at 10 minutes) and at most
  300 MB (Instagram). That is about 4 megabits a second for a 9 minute film.
- Facebook gets it through the Page video route in parts (`/videos`), because the Reels route stops at 90 seconds.
- **TikTok decides per account** how long a film may be: 3, 5 or 10 minutes. The poster cannot see that limit. Check it in the
  app before the first film. A film over it is reported as uncertain, and the other three platforms are not affected.
- YouTube treats a vertical video over 3 minutes as a normal video, so its wide cover matters.

## Is it alive?

- The first run in each slot makes a commit named `slot`, even when the queue is empty. A watcher elsewhere can read its
  time: none for two days after a planned slot means that both timers are dead or that runs fail.
- Two slots in a row opened by the backup schedule give an alert that the outside timer is dead.
- GitHub stops schedules after 60 days without a commit, so a quiet repo gets one commit a month, also with posting off.

## Settings

Secrets: `YT_CLIENT_ID`, `YT_CLIENT_SECRET`, `YT_REFRESH_TOKEN`, `META_PAGE_ACCESS_TOKEN`, `META_PAGE_ID`,
`META_IG_USER_ID`, `POSTFORME_API_KEY`, `STATE_KEY`, `CONFIG`, and optionally `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.

`CONFIG` is one JSON object with exactly these fields: `label` (name used in alerts), `timezone`, `slot_hours`,
`slot_days`, `short_hours` (`[]` for no Shorts; all hours together at least 4 apart), `language`, `yt_handle`, `fb_page_name`, `ig_username`, `tiktok_name`, `fb_control_url` (a reel known to be public),
`fb_comments` (the comment wordings, used in turn; `[]` for none), `meta_app_live` (set to `true` by hand once the Meta app is Live; there is no known API for it), `banned_words`, `required_words` (each must be in every caption, such as the word that
says the story is made up). If the hours change, change the backup hours in `publish.yml` too: they must cover the slot and the six hours after it.

On a PC, `private/config.json` holds `CONFIG` and `private/local.json` holds `{"repo": "...", "vault": "..."}`. The
folder is never tracked. `python push_secrets.py --send` sends everything to the repo that `origin` points at, and never
replaces a `STATE_KEY` that is already there.

## Queue a video

`python enqueue.py add video.mp4 meta.json --cover tall.jpg --wide wide.jpg` (`"kind"` in the JSON says `film` or `short`, split at 90 seconds; a Short needs no `--wide`; if Short hours are added while posting is on, one false "slots passed" alert may come; fields are described at the top of `enqueue.py`).
The file must be 30 or 60 fps with its index first (ffmpeg `-movflags +faststart`). Hashtags are added to every caption. `python enqueue.py list` shows the queue.

The tall picture (9:16) goes to Facebook and Instagram, the wide one (16:9) to YouTube.

## Go live

Run in this folder, in Git Bash. Once, first: `py -m venv .venv` and `.venv/Scripts/python -m pip install --require-hashes -r requirements.txt`. Stop at the first step that does not end as described.

0. Ready first: the owner's go-ahead for a public repo; `gh auth status` shows the right account; `private/config.json` has a
   real `fb_control_url`, and `meta_app_live` is `true` only if the Meta app is Live. Then set these for all steps:

       PY=.venv/Scripts/python; REPO=$($PY -c "import json; print(json.load(open('private/local.json'))['repo'])")
       go() { gh workflow run publish.yml --repo "$REPO" -f command="$1" && sleep 15 &&
              ID=$(gh run list --repo "$REPO" --workflow publish.yml --event workflow_dispatch --limit 1 --json databaseId --jq '.[0].databaseId') &&
              { gh run watch "$ID" --repo "$REPO" --exit-status >/dev/null; echo "exit $?"; gh run view "$ID" --repo "$REPO" --log | grep -F "Run" | tail -20; }; }

1. **Scan.** `git status --short` (prints nothing), then `$PY tools/scan.py` (must say `clean`), then
   `git log --format='%an %ae %ad %cd' | sort -u` (only the bot, every time ends in `+0000`), then
   `cp tools/pre-push .git/hooks/pre-push`.
2. **Create the repo.** `gh repo create "$REPO" --public`
3. **Push.** `git remote add origin "https://github.com/$REPO.git"`, then `git push -u origin main`, then at once
   `gh workflow disable publish.yml --repo "$REPO"`, so the backup schedule does not run without secrets. (If it is not found yet,
   wait a few seconds and repeat.) Wait for the tests: `gh run list --repo "$REPO" --workflow tests.yml` must say `success`.
4. **Secrets.** `$PY push_secrets.py` (every name `present`; the two Telegram ones may be missing), then
   `$PY push_secrets.py --send` (must end with `All names are on the repo.`).
5. **Init.** `gh variable list --repo "$REPO"` must not show `PUBLISH_ENABLED`. Then `gh workflow enable publish.yml --repo "$REPO"`
   and `go init` (`state_created`), then `git pull --rebase`. Once only, never again.
6. **Check.** `go check` must exit 0 with four times `login_ok`, then `control_visible` and `telegram_ok`. It exits 1 while the
   Meta app is not Live.
7. **Dry run.** Queue the first videos with `enqueue.py add` (below), then `go dry-run`: four times `would_post`.
8. **Clock.** Set up the outside timer (next section) and use its test button. A new run must appear in
   `gh run list --repo "$REPO" --workflow publish.yml` and say `switch_off_dry_run`.
9. **On, only after the owner's yes.** `gh variable set PUBLISH_ENABLED --repo "$REPO" --body yes`. The next run posts if a slot
   began less than 3 hours ago, else at the next slot. Off again: the same with `--body no`.

## Comments under the Facebook videos

Off unless the repo variable `FB_COMMENT` is exactly `on` and `fb_comments` in `CONFIG` has wordings. Then each video first sent after
the switch gets one comment as the Page, once the public has been seen to get the video. It is asked for once, for ever: after a refusal
or a lost answer the publisher only looks for it, then tells you. It never holds a post. Pinning is by hand; the alert has the link.
The Page token needs `pages_manage_engagement` and `pages_read_user_content`. Before switching on, try one real video by hand.
On: `gh variable set FB_COMMENT --repo "$REPO" --body on`. Off: the same with `--body off`.

## Outside timer

`POST /repos/<owner>/<repo>/actions/workflows/publish.yml/dispatches` with body `{"ref":"main"}`, at each slot and again
20 minutes later, in the slot time zone. Headers: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`,
`Content-Type: application/json`. The token is made by the owner and needs Actions read and write on this repo only. Any 2xx
answer is good. Turn on its e-mails for failed calls.

## Tests

`python -m unittest discover -s tests` uses a pretend internet and clock (about 3 minutes). `python tests/breaks.py` breaks one
rule at a time in a copy and checks that the tests notice (several minutes, `python tests/breaks.py TikTok` for some). `python tools/scan.py` looks for names, logins
and places; run it before every push (`cp tools/pre-push .git/hooks/`). The bot commits to `main`, so pull before a push.

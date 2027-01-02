<p align="center"><img src="docs/icon.png" width="112" alt=""></p>

<h1 align="center">I Need A Budget</h1>

<h3 align="center">Give every dollar a job.</h3>

<p align="center">An envelope budget for your Mac or Windows PC. Download your transactions from
any bank; it sorts them and asks only about the rest. Free, with no account and no cloud of ours:
your budget stays in a folder you choose.</p>

<p align="center">
  <a href="https://github.com/DigitalN/I-Need-A-Budget/releases/latest"><b>Download for Mac or Windows</b></a>
  &nbsp;·&nbsp; <a href="#how-it-works">How it works</a>
  &nbsp;·&nbsp; <a href="#your-budget-stays-yours">Privacy</a>
</p>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/budget-dark.png">
  <img alt="The Budget page: Ready to assign, and each category's Budgeted, Assigned, Spent and Available" src="docs/screenshots/budget-light.png">
</picture>

<sub>All pictures use a made-up budget.</sub>

## How it works

1. **Download** your transactions from your bank's website and leave them in Downloads.
   The app picks them up.
2. **Clear the Inbox.** It categorizes what it recognises and asks about the rest, one
   click each.
3. **Give every dollar a job.** When a paycheque lands, **Assign money…** tops up each
   category to what you budgeted.

## Only asks what it doesn't know

> “Is **Costco Gas** the same as **Costco**?”

Store numbers and typos are tidied away. Refunds go back where the money came from; a
friend paying you back for dinner is matched to the dinner. Press 1–4 to pick, ⌘Z to undo (Ctrl+Z on Windows).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/inbox-dark.png">
  <img alt="Two Inbox items: an e-transfer that looks like a share of a dinner, and a refund headed back to Household" src="docs/screenshots/inbox-light.png">
</picture>

## Ready to assign adds up

The line under Ready to assign ties it to what's in the bank. Overspend a category and it
comes out of next month's Ready to assign, as in YNAB and Actual Budget. Settings has two
other ways: out of this month's straight away, so it's never more than what's in the bank,
or the category carries it over.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/ready-to-assign-dark.png">
  <img alt="Ready to assign, how it adds up, and the line tying it to the money in Chequing" src="docs/screenshots/ready-to-assign-light.png">
</picture>

## Subscriptions and bills, found for you

> “Netflix was cancelled on 2026-08-02, but it charged you again”

It spots what charges you on a steady rhythm, asks when a price changes, and warns you
when something you cancelled charges you again.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/subscriptions-dark.png">
  <img alt="Subscriptions and bills, each with its category, price, next charge and cost a month" src="docs/screenshots/subscriptions-light.png">
</picture>

## See where it goes

Net worth, and money in and out, month by month. Click any figure for the transactions
behind it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/screenshots/charts-dark.png">
  <img alt="Charts of net worth and of income against spending, month by month" src="docs/screenshots/charts-light.png">
</picture>

## Also

- **Any bank or credit union.** Quicken, Money and QuickBooks files (QFX, OFX, QBO) work
  as they are; a CSV is set up once.
- **Nothing twice.** Overlapping downloads are fine.
- **Credit cards, YNAB-style.** Card spending sets money aside for the payment; assign
  extra to pay a card down faster.
- **Coming from another budgeting app?** While you set up a new budget, drop YNAB's or
  Actual Budget's export on the first step: the app brings your categories, the money in each
  and which payees go where over itself, on your computer. From any other app or a spreadsheet,
  or for YNAB's targets, an AI assistant you already use, like Claude, brings them over for you.

## One budget, on any of your computers

Your budget lives in a folder you choose, with its backups and the bank files it imported. The
setup suggests **I Need A Budget** in a folder OneDrive, Google Drive, iCloud Drive or Dropbox keeps
on that computer, and offers each of them it finds (or **Choose…** any folder). A copy updating
from an earlier version asks where, before anything else, and moves its budget there. Settings →
Budget folder shows where it is, with **Open** and **Move…**.

To use it on another computer too, Mac or Windows, keep the folder where OneDrive, Google Drive,
iCloud Drive or Dropbox syncs it (or on a drive you take along). Install the app on the other
computer and choose **Open my budget** in its setup. Your sync tool carries the budget: the app never goes online for it.

Use one computer at a time. The app saves the budget into the folder a few seconds after you stop
making changes, and when you quit; the other computer takes it from there. If the budget is still
open on another computer, the app says so when it opens. If the folder isn't available (a drive
unplugged, a sync tool not running), your changes stay on this computer until it's back.

When the two don't line up, it asks, and saves nothing until you choose:

- **This budget changed on two computers**: each one changed it since the last save they both
  had. It shows what each changed.
- **The budget in the folder is older than this one**: a backup you copied in, say.

**Use it** takes the one in the folder, **Keep this** keeps this computer's. The one you don't keep
goes into Backups.

## Your budget stays yours

No bank login, no account to make, no subscription, no cloud of ours. The only thing the app
connects to is GitHub, to update itself.

When you quit after changing something, a backup of the budget goes into the budget folder's
**Backups**, and is kept for four months. To restore one, quit the app on every computer, then
copy the backup into the budget folder (Settings → Budget folder → Open) as `Budget.inab`,
replacing the one there. The first computer you open asks once, "The budget in the folder is older
than this one": choose **Use it**, and your other computers take it from there.

Until you've chosen a folder, backups are in **I Need A Budget Backups** in Documents (in the
app's data folder's Backups while it can't write there, moved over once it can). To restore one of
those, quit the app, open its data folder (Settings → Your data → Open), delete `budget.db-wal` and
`budget.db-shm` if they're there, and copy the backup in as `budget.db`, replacing the one there.

## Install

On a Mac:

1. Download the `.dmg` from the [latest release](https://github.com/DigitalN/I-Need-A-Budget/releases/latest).
2. Drag **I Need A Budget** into **Applications** and open it.
3. The first time, macOS says it can't check the app for malware (it isn't notarized by
   Apple). Click **Done**, then in **System Settings → Privacy & Security** click
   **Open Anyway**. Only once.

On Windows 10 or 11:

1. Download `I-Need-A-Budget-<version>-Setup.exe` from the [latest release](https://github.com/DigitalN/I-Need-A-Budget/releases/latest)
   and open it.
2. Windows says "Windows protected your PC" (the installer isn't signed). Click **More info**,
   then **Run anyway**. Only once.
3. It installs for you alone, with no administrator needed, and adds I Need A Budget to the
   Start menu.

In Docker, on a home server, used from a browser (there's no Linux app):

1. Copy [compose.yml](scripts/docker/compose.yml), and put these in a file named `.env` beside it:
   `INAB_PASSWORD=<your password>`, and `TZ=<your time zone>`, such as `America/Toronto` (UTC without it).
2. Run `docker compose up -d`.
3. Open `http://<your server>:8765`. Any user name works, with that password.

Keep it on your home network or a VPN, or behind a proxy with HTTPS: not straight on the internet.
Everything is in its `/data` folder, in one Docker volume. Bank files put in `/data/Downloads` are imported, as from
Downloads, or drop them on the page. It backs up once a day after a change and when it's stopped. To
update it, run `docker compose pull`, then `docker compose up -d`.

Its backups are in that volume too, so **`docker compose down -v` deletes your budget and its backups
together**. Copy them out now and then, into a `Backups` folder beside compose.yml:

```bash
docker compose cp "budget:/data/I Need A Budget/Backups" .
```

To restore one:

```bash
docker compose stop
docker compose cp "Backups/<the backup>.db" "budget:/data/I Need A Budget/Budget.inab"
docker compose start
```

Then open the page and choose **Use it**.

Bringing a budget over with an AI assistant doesn't work in Docker: its folder is inside the container,
where the assistant can't reach it. YNAB's and Actual Budget's exports work as in the apps.

The Mac and Windows apps update themselves from then on. A short setup asks where to keep your budget, then walks you
through your files, categories and balances. Start a few months back if you like: they catch up in one click.

## License

Free and open source under the [GNU GPL v3](LICENSE): use it, change it and share it, but
what you share stays open too. Keep the [NOTICE](docs/NOTICE) file with it. To build it
yourself, see [DEVELOPMENT.md](docs/DEVELOPMENT.md).

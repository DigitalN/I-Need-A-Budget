# I Need A Budget

An envelope budget (like YNAB or Actual Budget) built around the files banks let you
download, as an app for the Mac and Windows 10 or 11 (not Linux): Python + pywebview, one window,
SQLite, the same code on both. Building, the release checklist, how
updates work and the dev preview are in @../docs/DEVELOPMENT.md. What it does for the user is in
README.md. The words for things (categorize, file, transfer vs e-transfer, payment
category, recurring charge...) are in `docs/CONTEXT.md`: use them in the page, docs, comments
and issues.

The maintainer banks with Tangerine: a chequing account and a Mastercard, maybe a line
of credit later. Other people's copies will use other banks (RBC, ATB, credit unions),
so nothing may assume Tangerine. Data comes from the files banks let you download (OFX /
QFX / QBO, CSV). They moved here from Actual Budget and have restarted budgets several
times before: losing history or having to rebuild is the thing to avoid.

## Privacy: the first rule

**No private financial data may ever reach GitHub.** The repository is public: code,
commits, issues, PRs and release notes can all be read by anyone. That covers bank files, the
database, account or card digits, people's names (e-transfers), employers, payees
that are local businesses, category names that reveal finances, and real amounts.

- All data lives outside the repository. On a Mac: `~/Library/Application Support/I Need A Budget`
  (database, settings, `Imported Files/`), `~/Library/Logs/I Need A Budget`, and the
  backups in `~/Documents/I Need A Budget Backups`. On Windows: `%LOCALAPPDATA%\I Need A Budget`
  (the same, with `Logs\` inside it) and `I Need A Budget Backups` in Documents (the folder
  Windows says is Documents: OneDrive may have moved it). From 1.5.0 the budget also lives in the
  budget folder the person chooses (`Budget.inab`, `Backups/`, `Imported Files/`; suggested:
  `I Need A Budget` in a folder their sync tool keeps, OneDrive, Google Drive, iCloud Drive or
  Dropbox, in Documents when the tool keeps Documents; in Documents when there's none), which
  their sync tool may copy to every computer they use: never one inside a checkout.
- `.gitignore` excludes bank files and databases. `scripts/hooks/pre-commit` (switched on
  with `git config core.hooksPath scripts/hooks`; First Time Setup does it) refuses
  commits with those files, card-number shapes, or any word in `.git-denylist`, a local,
  ignored list of private words (it lives in the main checkout: the hooks and the test find
  it from a git worktree too). `scripts/tests/test_privacy.py` checks the working tree the same
  way. Never bypass the hook, and never weaken these checks.
- Tests and examples use made-up data only ("SAMPLE CAFE CALGARY AB", made-up amounts).
  Build card file names in code (`scripts/tests/helpers.CARD_FILE`) so no card-number shape
  appears in the source.
- `payees.BRANDS` is for well-known chains only, never local businesses someone uses.
- The user's own categories were seeded straight into their data folder by a one-off
  script outside the repo. There's no personal seed data in the code.
- To test against real data, use a throwaway folder (`INAB_DATA_DIR=…`, or the preview's
  default `~/Library/Caches/I Need A Budget-preview`) and copies of the files. Don't
  print real data into commit messages, docs or PRs.

## Debugging

Application logs: `~/Library/Logs/I Need A Budget/app.log` on a Mac,
`%LOCALAPPDATA%\I Need A Budget\Logs\app.log` on Windows (rotating, 3 × 1 MB). Page
(JavaScript) errors are forwarded there too. When the user reports a bug, **read the log
first**. The updater logs `Automatic updates off: <reason>`, `Up to date at`,
`Downloading`, `ready to install`, `Installed …` or `Update check failed: …`. On Windows the
app logs `Installing … after quitting`, and its installer, once the app has gone, `Installed …`
or `Couldn't install …: its installer failed (exit code N)`; at a log-off `Not installing …
while logging out`, and at the next launch `Installing …, kept from logging out, before the
window opens`. "Up to date" also when no release has been published yet: merging isn't
releasing.
`Page connected` means the window loaded and reached Python. `The budget's currency is USD, from …`
when a file first sets it (issue #76), `… not imported: This file is in USD; your budget is in CAD.` and
`… skipped: it's in USD; your budget is in CAD` for what doesn't fit. `Backed up the budget to …`
at a quit after a change (`No backup made: …` when nothing changed since the newest one),
and at launch only when no backup holds the budget as it is: after a session that didn't
quit normally, at the first launch of 1.4.0 (no file named in meta yet), or after the
newest was deleted by hand. With a budget folder (ADR 0008) those go into its `Backups/`, and it
logs `Saved the budget to …/Budget.inab`, `Took the budget saved on <computer> at …` (rule 2),
`The budget saved on … is the same as this computer's` (rule 3), `Kept this computer's budget; …`
or `Kept the budget saved on …` (an answer to its question; a backup copied in is `the budget copied
into the folder` in each), `Not saving over the budget saved on …: it arrived since`, `The budget folder … can't be reached` and `… is back`, `Moved the budget
to …` (1.5.0's first launch, Move…) and `Opened the budget in …` (Open my budget). Where it suggests
the budget folder: `Sync folders on this computer: OneDrive, Dropbox` (or `none`), the tools' names only.

To reproduce without touching the user's data: `INAB_DATA_DIR=<tmp folder>` (logs go to
`<tmp folder>/Logs/`, backups to `<tmp folder>/I Need A Budget Backups/`, and the budget folder
it suggests is `<tmp folder> budget folder`, beside it; it never looks for this computer's sync folders:
`INAB_SYNC_FOLDERS="OneDrive=<a folder>"` makes some up, several separated by `os.pathsep`, as the
preview does), `INAB_COMPUTER=PC-B` to name the computer
(two copies on one budget folder), and `INAB_TODAY=2026-10-12` to pin "today" (an account added then is added that day: `util.stamp`). To see the interface,
run the dev preview (`python3 scripts/preview.py`, or the `preview` entry in
`.claude/launch.json`) and open it in the browser pane: it's the real page driving the
real engine over localhost. Claude's shell can't screenshot the app's own window.

## Architecture

All in `Application Files/`:

- `main.py`: launcher. Logging, single-instance lock, where backups go (`BACKUP_DIR`, until a
  budget folder is chosen) and every way of quitting (`_before_quit`: the backup and the save into
  the budget folder, `_back_up`, then a waiting update; `_should_quit` for the ways the system
  asks), the pywebview window, the Downloads watcher thread, the budget folder's watcher thread
  (`_watch_folder`, issue #189: `service.budget_folder_look` every few seconds, outside any
  request, telling the page each new state as a `budget_folder` event; it stops at quit), the
  updater, and `Api`, which exposes `call(name, args)` to the page, and, outside requests,
  `choose_folder` (the folder dialog) and `look_before_quit` (the save as the page quits). One
  look at the budget folder at a time (`_folder_round`): the watcher's round or the page's as it
  quits, and none once a quit has saved (it would leave this computer's note in the folder). The
  look at launch (`budget_folder_look(at_launch=True)`) comes before anything else. Whatever a
  Mac and a Windows PC do differently it asks `THIS_COMPUTER` (computer.py). `VERSION` here is
  the app's only version number.
- `computer.py`: what a Mac and a Windows PC do differently, behind one interface (issue #182):
  `computer.this()` picks `computer_mac.Mac` or `computer_windows.Windows`, the one place that
  looks at `sys.platform`. Its methods: this computer's data, log, Documents and Downloads
  folders (Windows asks for its Known Folders: a Documents OneDrive moved isn't `~/Documents`);
  its name (`computer_name`, for "saved on …" and its files in the budget folder: a Mac's Computer
  Name from System Settings, never its network name, which changes with the network; Windows'
  device name); the folders its sync tools keep (`sync_folders`, only looking: iCloud Drive and
  `~/Library/CloudStorage` on a Mac, OneDrive's environment variables, Google Drive's My Drive,
  iCloud for Windows' `iCloudDrive` on Windows, Dropbox's `info.json` on both; the pure part,
  `computer.sync_folders_found`, puts the one keeping Documents first, suggesting Documents, and a
  work or school OneDrive last); the one-copy lock and what a second launch does; the window's first size, remembered frame,
  Dark mode and theme; whether it can draw the page (`can_draw_the_page`: Windows without WebView2
  says so and stops); `when_asked_to_quit(should_quit, called_off)` (⌘Q, the Dock, logging out;
  `called_off` when Windows doesn't log off after all), `quit`,
  `bring_forward`, `on_main_thread`; opening a folder, file or web page; `trash` (Set up with AI into
  the Trash: `NSFileManager trashItemAtURL` on a Mac, the shell's `SHFileOperationW` with
  `FOF_ALLOWUNDO` on Windows, never a dialog and never a delete for good: a drive with no Recycle
  Bin, `SHQueryRecycleBinW`, is refused; OSError when it can't); `copy_text` (NSPasteboard, Windows'
  CF_UNICODETEXT: Copy's last resort, after the page's own copy and the Clipboard API); where the app is
  installed, moving it there and relaunching; the update token's keeper, `curl`, `gh`, and the
  update's steps (`why_updates_off`, `folder_for_update`, `take_update`: on a Mac the disk image
  and codesign, `swap_in`). `computer_mac.py` is the only file using AppKit, Foundation, objc,
  PyObjCTools, fcntl or the Mac's own tools; `computer_windows.py` the only one using Windows'
  APIs. Both import anywhere (each system's modules are imported in its methods), so their pure
  parts are tested on either. On Windows (#187) the window is pywebview's WinForms form drawing
  the page with WebView2 (Edge's engine, through pythonnet); `when_asked_to_quit` replaces
  pywebview's FormClosing handler before the window is made, to tell the person's closes from
  Windows' own by the message being handled (a comctl32 subclass from when the window is made:
  WinForms' CloseReason stays stale after a cancelled close), which also sees WM_ENDSESSION say a
  log-off is called off; the window's frame is kept in the registry (`HKCU\Software\I Need A Budget`); the
  copy holding the lock keeps the mutex (`RUNNING_MUTEX`) the installer's AppMutex waits for. Its
  updates and the token are #188's (`windows_update.py`).
  `scripts/tests/test_computer.py` checks each keeps to its own file.
- `INeedABudget.spec`: the PyInstaller build on either system, each with its own side of pywebview
  and computer.py only. A Mac makes `I Need A Budget.app` (`scripts/build.sh`); Windows a folder
  with `I Need A Budget.exe` (its `.ico` from `scripts/make-ico.py`, a version resource with the
  copyright), which `scripts/installer.iss` (Inno Setup 6.3 or later) installs: `scripts/build-windows.sh`
  makes `I-Need-A-Budget-<version>-Setup.exe`. Per-user, no administrator, into
  `%LOCALAPPDATA%\Programs\I Need A Budget`, a Start menu entry, an uninstaller that leaves the
  data, a check for WebView2, unsigned (ADR 0009). Never change its `AppId`: an update installs
  over the copy it finds by it. `scripts/tests/test_windows_app.py` checks both.
- `service.py`: everything the page can ask for. `BudgetService.dispatch()` runs only
  methods marked `@exposed`; results are `{"ok": true, "result": …, "step": …}` (`step`, on a
  change or an undo: the undo step it made, so a toast's Undo reverses exactly its own; None
  when it made none, and its toast then has no Undo; a read has no `step`) or
  `{"ok": false, "error": "…"}`. Raise `UserError` (`errors.py`) for messages the user should see, in service.py, ledger.py and inbox.py alike; any other exception is logged with its traceback and shown as "Something went wrong (…). Details are in the log." Months and dates from the page are checked on the way in.
  Every request shares the budget (`turns`, budget_folder.py's `Turns`) but the budget folder's
  (`FOLDER_REQUESTS`) and the file dialog's (`CHOOSING_REQUESTS`: Choose… and Learn from YNAB or Actual Budget,
  which take their turn once the dialog is closed; see Key rules).
  The preview and most tests drive this same class.
- `db.py`: schema, upgrades, the shared connection behind a lock, **undo** (triggers record
  inverse SQL; `db.write("Label")` makes one undoable step; an update records only the
  columns it changes (compared exactly: a payee renamed by case only counts), and nothing
  when it changes none; a write without a label that changes anything clears undo, unless
  `keep_undo`; `big_step()` marks a step ⌘Z asks about first;
  `steps_made()` is the step a request made, for its toast's Undo; see Key rules). Schema is at
  version 14. To change it: raise `SCHEMA_VERSION`,
  add the column to `SCHEMA` *and* an `ALTER TABLE` step in `_migrate` for existing
  databases. Upgrades copy the database to the backups folder
  (`budget-before-upgrade-v14-to-v15-<date and time>.db`) first. The
  user's real database has real data in it: test every upgrade on a copy of it first.
- `backups.py`: backups ([ADR 0004](../docs/adr/0004-live-budget-stays-out-of-synced-folders.md)).
  `at_quit` and `at_launch` (a backup only if `changed`: the budget's `digest` differs from
  the one kept in meta at the last backup, or the file that backup made, whose name is kept
  there too, is in neither backups folder), one complete file each (`VACUUM INTO`, then
  renamed), `prune` (four months; the `-wal`/`-shm` SQLite leaves beside a backup opened in
  place go with it; with a budget folder only this computer's, by the tag in their names),
  `move_old` (the data folder's old `Backups/`, and Documents' into a budget folder, never into a
  folder inside the one it empties: a backup with no computer's tag in its name, 1.4's, gets the
  moving computer's, `with_tag`, so it's that computer's to prune; given the `db`, the newest's name
  in meta follows it, `_follow`, so `changed` still finds it), `remove_folder` (a folder a
  move emptied, tried again while a sync tool holds it, as budget_folder.py does a file; the log
  says what's still in one it leaves).
  `scripts/tests/test_backups.py` covers it, every way of quitting included.
- `budget_folder.py`: the budget folder ([ADR 0008](../docs/adr/0008-the-budget-lives-in-a-folder-you-choose.md),
  issue #183; the window's side is #189's, below). `BudgetFolder` saves the working
  copy into the folder whole as `Budget.inab` (a copy in the data folder's `Saves/` with meta
  `save`: id, counts (one version vector over computers, each one's count of its events), computer,
  time, versions; recorded as this computer's before it goes into the folder under a hidden name,
  renamed, retried while Windows or a sync tool holds the file; meta `save_landed` names the
  `Budget.inab` it saves over until it's there), a few seconds after changes stop and at quit,
  only when `backups.digest` changed. `check` (every few seconds) keeps to ADR 0008's five rules
  and nothing else: conflict copies `Budget.inab` includes, or with its contents, go into `Backups/`
  (one only this computer's save includes, once that save is `Budget.inab`);
  `Budget.inab` is taken only when it includes this computer's last save or take and nothing changed
  here (after the page's requests under way: `Turns`); a save with this computer's very contents is
  joined (`_join`, a new event with one count of its own); everything else asks (`older`,
  `two_computers`; `two_computers()` for `changes.compare`; `keep_this`, `keep_other`, whose answer
  is a new event after both sides, `_answer`); nothing is written while anything is unsettled. A
  backup copied in keeps no meta `save`: an old save, which asks. A `Budget.inab` gone once this
  computer's save was there asks (`missing`); a newer budget format is refused; a folder that can't
  be reached is waited for; `move_to` (every other budget file in the old folder into the new one's
  `Backups/`; never into a folder the move empties or one inside it: the data folder, the backups
  folder in use, Documents' at the 1.5.0 upgrade, or the budget folder's Imported Files; once
  `Budget.inab` has landed nothing undoes the move, a file held just after it included),
  `open_from` (as for `move_to`, the backups from before a budget folder, 1.4's in Documents, follow
  the budget; another budget folder's `Backups/` stays), notes of where it's open. Every move of
  backups goes through `_bring_backups`. This computer's id in saves is new for each
  budget and machine (`computer.json`, `computer.machine_id`); its files in the folder are named by
  its name and the start of that id (`computer_tag`, `tag_in`; its earlier tags kept in
  `computer.json`, so `prune` deletes backups named by them as its own, and its note named by one
  goes when it writes its note: a new id names the note again). Its name is
  `this_computer()`: `INAB_COMPUTER` (two previews on one folder), else the system's
  (`computer_name`). Never by a clock. `scripts/tests/test_budget_folder.py`
  covers it with two data folders sharing one folder, `test_budget_folder_random.py` on random
  histories (the arbiter).
  **In the window** (issue #189): service.py's `budget_folder_look` (at launch, the watcher's
  round, or `now` as the page quits) works out, once per other save, what each side changed for
  the one question (`budget_folder_question`, from `changes.compare`). It decides nothing: a side
  with nothing to show is still asked about. The page (`folderChanged` and its neighbours in
  index.html) keeps `state.folder`: a strip at the top for what stops a save (no folder yet,
  unreachable, still syncing after 10 s, missing, moved, newer, and the question while it waits),
  and pop-ups for what only you decide, never over a pop-up of yours, a drag or a box you're typing
  in: the first launch of 1.5.0's "Your budget now lives in a folder you choose" before anything
  else, open on another computer and a newer version at launch, and the question, "The budget in
  the folder is older than this one" or "This budget changed on two computers" (each side's
  summary, Show every change; Use it / Keep this), also as the app quits (with Quit and choose
  later). An open question closes once it's answered on the other computer. Onboarding's first
  step is Start a new budget or Open my budget. Start a new budget is offered in each folder a sync
  tool keeps (`budget_folder_places`, from main.py's `sync_folders` hook: "Start a new budget in
  OneDrive", the first one suggested), or anywhere with Choose…; with none, one line says so (it
  works on this computer alone). A folder outside them all is said, never asked about, once the
  budget is there ("…only this computer has it", `look_in_budget_folder`'s `synced_by`). The first
  launch of 1.5.0's pop-up and Settings' Move… offer the same folders (Move…, all but the one it's
  in); Settings has the folder, Open and Move…. A take
  toasts "Updated with changes saved on PC-A" and redraws once you're free. The page says "this
  computer", never which system it is. `scripts/tests/test_budget_folder_window.py` and the quit
  tests in `test_backups.py` cover it.
- `importer.py`: detects and parses OFX/QFX/QBO from any bank, Tangerine card and bank
  CSVs, RBC's CSV (every account in one file, so a file has `parts`), CSVs set up once
  (`csvlayout.py`), and an old budgeting app's export (`LEARNT_FORMATS`, learnt from, never
  imported as transactions, never moved into Imported Files: Actual's CSV, whose Notes are the
  bank's text only when SimpleFIN wrote them (a reward rate in front, or a province's code after
  the town: `_actual_description`; tags and notes of the person's own teach the payee's name),
  Actual's export zip, whose `db.sqlite` is copied out and opened read-only (the bank's text is
  `imported_description`, else the payee, never the notes), and YNAB's `… - Register.csv`, in its
  zip or loose, or the All Accounts export with the same columns; YNAB's `Plan.csv`, zipped or
  loose, is its plan, read first). The plan of each becomes a `setup_file.Setup` in
  `old_budgets.py`. `learn_from_export`
  makes the categories an export names, in their groups (Ready to Assign and income categories are
  the app's Income; card payments and transfers are skipped), until the budget has a category of
  yours; after that it teaches only categories the budget has, by name and old names (decided on
  #212). Account matching and fingerprint dedup; it only adds rows, whose ids then
  arrive in the inbox (`Inbox.arrive`), and notes every transaction each file has
  (`import_rows`, for Remove import). Its docstring has the rules.
- `csvlayout.py`: pure. Any bank's CSV: spots a table of dates and amounts (skipping a
  preamble), guesses which column is which, names the layout by its header, reads rows.
- `banks.py`: bank names. Free text on accounts; `canonical()` turns what files call a
  bank into one spelling ("Royal Bank of Canada" → RBC) and `slug()` keys accounts by
  bank and number across file types. `SUGGESTED` only feeds suggestions while typing.
- `payees.py`: pure. Cleans bank descriptions (processor prefixes, store numbers,
  truncated towns/provinces), recognises chains (`BRANDS`), e-transfer people, EFT and
  bill-payment organisations, and hints (transfer / interest / income / cash / fee).
  Tangerine's wording first, then other banks' (RBC, TD, BMO...), which only see text
  Tangerine's rules didn't match. `find_similar()` is the fuzzy match (rapidfuzz):
  "SAVEWAY 1532" → Safeway.
- `ledger.py`: accounts and balances (worked out from one anchor balance), the balance
  check (`balance_difference`: what a file's balance says that the transactions don't), the
  special categories (Income, a payment category per debt account, Interest & Fees),
  resolving/renaming/merging payees, spotting and merging an account imported twice.
- `learn.py`: category guesses from history (amount- and recency-weighted votes), mixed
  payees, unusually big charges, refunds, e-transfer shares of a shared expense,
  card-category hints.
  `analyze()` returns options, whether it's sure, a reason, and an inbox group key.
- `inbox.py`: an inbox item from arrival until it's categorized, split or a transfer.
  `Inbox(conn, today)`: `arrive` (an import's new rows), `recheck`, `view` (what the Inbox
  page shows: suggestions, today's reason, the item's question, its final group key and
  guess), and every decision: `categorize(txn_ids, category_id, recheck_payee)`,
  `accept_all`, `split`, `mark_transfer`, `not_a_transfer`, `send_back`, `ask_again`, `put_back`,
  `same_payee`, `new_price`, `set_always_ask`, and the balance adjustment: `check_balance`
  (after every import into an account), `remove_adjustment`, `keep_both`, `drop_adjustments`
  (Set balance). **Only it puts a transaction in the inbox or
  takes it out**, from every page (the Transactions page and the transaction pop-up too).
  It asks learn.py for suggestions and subscriptions.py for the recurring-charge rules;
  service.py wraps each call in its undo step. `scripts/tests/test_inbox.py` drives it directly.
- `transfers.py`: pairing the two halves of a transfer between own accounts, for the inbox
  (which adds the other half in an account kept by hand: see Key rules).
- `subscriptions.py`: detection (steady rhythm; same price, or a once-a-month bill that
  varies), tracking with a name, category, price type and optional end date, price-change
  questions, "charged you again" alerts (after cancelling or after the end date, at any price). It links
  charges and keeps prices; what happens to a charge in the inbox is inbox.py's.
- `budget.py`: pure envelope math, credit cards included, and the three ways overspending
  is paid for (the Overspending setting). Its docstring states the rules and the
  invariant `scripts/tests/test_budget.py` checks on random histories (all three ways).
- `figures.py`: every money figure the pages show (Budget page, Dashboard, category
  pop-over and Spent list, Debt page, Assign money…, Catch up), from one reading of the
  database per request, with `budget.compute` as its core. It only reads: `service.py`
  makes the changes and arranges the figures for the page. Working one of these figures
  out anywhere else (service.py, index.html) is a bug. `scripts/tests/test_figures.py` checks
  it on random databases.
- `updater.py`: updates from the repo's GitHub releases (anonymously, or with a token if
  there is one): when to check, GitHub's answers, the token's shape, downloading. Checking,
  swapping in and relaunching are the computer's (moving into Applications too:
  `computer_mac.py`, which was `launch.py` until 1.5.0). `scripts/check-update.py` reads both
  layouts from a tag.
- `windows_update.py`: pure. Windows updates (issue #188, ADR 0009): the Ed25519 check of an
  installer's `.sig` with our release key (`release-key.pub`, built in; tested against RFC 8032's
  vectors), and the PowerShell helper that runs the installer once the app has quit and, for
  Restart now, opens it again. `computer_windows.py` reads the installer's version and starts the
  helper; nothing is installed while Windows logs off (`installs_after_quitting`): the checked download
  waits in the data folder's `Update waiting`, and the next launch checks it again and installs it
  before the window opens (`Updater.take_kept`).
- `settings.py`: settings, validated on every load and save: this computer's in `settings.json`
  (Appearance, Import from Downloads and its folder, updates, the Dashboard's months), and the
  budget's own, Overspending and Usual's months (`average_months`), in its `meta` (issue #153:
  a backup carries them, and changing one is a change for `backups.changed`). Figures reads
  them from there (`budget_settings`). Changing Overspending in Settings is no undo step and
  leaves ⌘Z as it is (`keep_undo`). An update never changes a setting a copy uses (Key rules).
- `util.py`: money in cents (and `MAX_CENTS`, the most any amount may be), months and dates.
- `old_budgets.py`: the plan in YNAB's `Plan.csv` (its groups, categories and months; no
  targets, no notes) and Actual's `db.sqlite` (groups, categories, `zero_budgets`' Assigned,
  Spent, Available with the `carryover` rule, Budgeted from `#template` lines, notes; a tracking
  budget gives Budgeted only), each as a `setup_file.Setup`: hidden, income, card payment and
  the old apps' own groups left out, a name two groups share numbered. Actual's schema is its
  own: when Actual changes it, this changes too. `scripts/tests/test_old_budgets.py`.
- `setup_file.py`: pure. The setup file an AI assistant writes in `Set up with AI` (issue #212,
  [ADR 0010](../docs/adr/0010-an-ai-assistant-sets-up-a-budget-through-a-setup-file.md)): `read`
  keeps every rule of `Instructions for your AI assistant.md`'s last section, The setup file
  (shipped beside index.html: the spec's `datas`), and returns every problem at once, each naming
  where it is (`Groceries, 2026-12: "spent" isn't whole cents`); `NotWritten` for a file that
  isn't JSON (yet). Names the app keeps for itself (`RESERVED_GROUPS`, `RESERVED_CATEGORIES`) are
  refused saying why; `Interest & Fees` becomes the app's own. A change to the format raises
  `VERSION`. Service.py's side: `setup_with_ai` (Yes: makes the folder, writes the instructions
  with `{{FOLDER}}` and `{{TODAY}}` filled in), `look_for_setup_file` (the page's look every
  few seconds while it waits, and at a launch during setup; a file that isn't JSON waits one more
  look, until it's unchanged; a good one goes in as one big step, `_bring_over`, and the folder to
  the Trash), `skip_setup_with_ai`, `open_setup_folder`, and at Start budgeting
  `_assign_brought_over`, from the figures kept in meta `brought_over`, and the Trash tried once
  more for a folder left behind. The Trash runs on a thread of its own, outside the budget's turn
  (`_trash_setup_folder`: the folder isn't the budget, and a log-off's save waits for the turn).
  `scripts/tests/test_setup_with_ai.py` puts the shipped instructions' example through `read`.
- `index.html`: the whole interface, vanilla JS, no external resources. Pages: Dashboard
  (where it opens), Budget, Inbox, Transactions, Accounts, Subscriptions, Settings, plus
  first-run onboarding (its unnumbered screens are `ob.ai`: "Coming from another budgeting app?" ('ask'),
  "Bring your budget over from YNAB or Actual Budget" ('export': a radio per export, Bring it over waits for a
  pick, Back to the question, Use an AI assistant for YNAB's targets) and the AI assistant's Bring your budget
  over ('wait')). Bring your budget over has
  Back (to the question, the folder to the Trash as with Skip), and so has 1. Files (bank files only): once
  something has come over it asks "Start over?" first (`service.start_over`, one big step: every category in your groups goes, with
  its amounts, the kept months and what YNAB's and Actual's exports taught; the app's own categories stay, Interest
  & Fees back where the app keeps it; what the app had filed in a removed category waits in the inbox again). A
  loose YNAB Plan.csv and Register.csv are one row (`_one_row_per_export`); a file dropped on 1. Files redraws
  it, and an export dropped on the question, the export screen or the AI screen is Bring it over (on to 1. Files,
  the AI folder to the Trash). `start_over` refuses when nothing has come over, and any undo while setting up draws
  the step again from what's true (`redrawAfterUndo`: undoing Start over lands on 1. Files). In the preview, Choose
  files… and the folder Choose… buttons open a Mac's own chooser through osascript (`mac_choose`), and elsewhere say
  they only work in the app. The steps bar's dots go back to a step already reached, never ahead: each step's Continue
  does work. The preview takes drops too: its script uploads them and it imports them as main.py's `_on_drop`).

## Key rules

- **Money is integer cents** everywhere (Python and the page's API). Negative means money
  left the account. Dates are ISO strings, months `YYYY-MM`.
- **Never change `importer.fingerprint()`** (or `fingerprints()`): already-imported rows
  would stop matching and every overlapping file would import twice.
  `scripts/tests/test_golden_fingerprints.py` pins them, and what an import stores (issue #79). Two identical rows in
  one file are both kept (the occurrence count is part of the fingerprint). A row is also
  a duplicate of one from a *different kind* of file in the same account with the same
  amount, up to `ledger.OTHER_KIND_DAYS` days apart (each matched once, nearest first),
  when at least one of the two falls within the other's file dates: the rows at the edges
  of two downloads (one ending Oct 15, the next starting Oct 16, or overlapping by a day)
  are two transactions (issue #124). A bank's CSV and Quicken file word and date things
  differently. Two rows of one file never take one transaction (`importer._one_row_each`, the
  review of #148): when one finds it by its fingerprint and the other by its bank ID (the bank
  re-dated one of two identical coffees, keeping its ID), the row whose bank ID it carries keeps
  it; the other is the transaction its own bank ID finds, or, with a bank ID the account doesn't
  have, a new one, stored under the same row's next occurrence when its fingerprint is taken
  (`_free_fingerprint`). Without a bank ID, both stay the one transaction, as before. A row
  alone in its file whose fingerprint finds a transaction carrying another bank ID (a past range
  listing only the second coffee) takes the one its own bank ID finds, when no row of the file
  has that and it's the same as the row (date, amount, wording): only transactions that can't be
  told apart change places, so a bank that numbers rows afresh can't swap two different ones.
- **Remove import deletes only what no other imported file has** (issue #148). Each import
  notes every transaction its file has, matched as well as added, and how the file has it
  (`import_rows`: date, wording, fingerprint, bank ID). A transaction another imported file
  has stays, under the earliest such file, the way that file has it (its date and the bank's
  wording; its fingerprint and bank ID where no other transaction has them, so the next file of
  its kind finds it), keeping what was decided (category, split, note, payee, transfer,
  recurring charge): where it would be if the removed file had never come in, so the balance
  check counts it from that file. A balance a later file set too stays (the same file imported
  again, two downloads the same day): Remove import took it back. Merge into… moves the copy's
  notes to the transaction kept. **A transaction whose place a file's row took** (one you added by
  hand, or a Check balance… adjustment: see the balance check) goes back, once no imported file has
  it, to what it was before that file came in (issue #149): the importer remembers what the file's
  row changed (`before_file`: its date, the bank's wording it didn't have, its hint and
  `after_import`, its payee) and `Inbox.put_back` restores it, keeping what you decided (a payee you
  chose since stays). The bank's date could fall inside an older balance that never had it. A Check
  balance… adjustment is a balance adjustment again; one that's still the app's waits in the Inbox as
  Check balance… made it, whatever the app did with the bank's row. Merge into… gives a dropped copy's
  to the transaction kept. The message after says so: "Removed 3 transactions · 1 you added stays".
  One a file's row took the place of before 1.4.1 wasn't remembered: it goes with its file.
  An import's "new" figure in Accounts → Imported files is what it holds now. A budget from
  before 1.4.1 only knew the file each transaction is under: the first launch after the
  upgrade reads the files kept in Imported Files again (`read_imported_files`, the same file
  by its sha256) to note the rest. A file that isn't kept there counts only for what it holds.
- **Never change what `payees.describe()` returns for text it already handles**: a
  changed key splits a payee in two. Add other banks' wording after Tangerine's rules,
  and check it on a copy of real data (every existing transaction must describe the same).
  `scripts/tests/test_golden_payees.py` pins describe()'s keys and hints for every rule and
  chain (issue #79); a new rule or chain adds its rows there. The one step before Tangerine's
  rules, a Name that only says the kind of transaction read with its Memo (`_TYPE_ONLY`),
  stays first (decided on #79). The other keys a budget keeps (an account number's
  `number:<bank>:<last4>`, Tangerine's nicknames, a set-up CSV's name and layout signature)
  are pinned in `scripts/tests/test_golden_account_keys.py`.
- **One currency per budget** (issue #76). Kept in `meta` (`currency`, `importer.budget_currency`),
  none until a file says one: an OFX statement's own `CURDEF` (a row's `ORIGCURRENCY` or `CURRENCY`
  never counts, and rows are read as they are), RBC's CAD$ or USD$ column, whichever most of an
  account's rows use (a row with both is read from that one), or a set-up CSV's column headed exactly
  "Currency" or "Devise" with the same code on every row (mixed codes or a blank say nothing). A file
  that says none (Tangerine's CSVs, a set-up CSV without that column, a transaction added by hand)
  always fits. The first import with a file that says one sets it, to the one most of that import's
  accounts say (each account once, whatever file it's in; a tie goes to more transactions:
  `importer.majority_currency`), straight away, before any file of it is imported, even when those
  files then wait on a question (decided on #76's review: put off for them, a file of the few could set
  it for good while they waited); Don't import on them later leaves it set. A file in Downloads you said
  Don't import to has no say, and waits until another file sets it. A waiting file whose
  need was worked out before is looked at again. Once set it never changes, and it isn't in Settings. Then a file all in
  another currency fails ("This file is in USD; your budget is in CAD.", `importer.OtherCurrency`),
  and in a file with several accounts only the other currency's are left out (`importer.fitting`),
  before `_accounts_to_ask` and `_balance_questions`, so they're never asked about; the file's toast
  says so ("RBC Chequing ••5678 skipped: it's in USD; your budget is in CAD", `skipped` in the
  import's answer) and so does the log, not Accounts → Imported files. Everything that reads a file to
  import it or ask about it goes through `service._parse_fitting`; a set-up CSV is refused before it's
  set up or asked which account. A dropped file's errors show in its toast. A refused file from
  Downloads waits at the top of the Inbox (need `currency`) with Don't import, and toasts with Open
  Inbox when it arrives (other files there the app can't read are logged and skipped, #47); onboarding's
  list shows it, unticked, with why. A Currency column's "CDN" is CAD. "$" stays
  for every currency: the currency only decides which files fit. A budget from before 1.4.3 takes the
  currency most of its accounts' kept files say at its first launch (`service.read_currency`, once:
  meta `currency_read`, which db.py writes for a new budget); none says one → none yet; an account whose
  files say another gets a line in the log, and its next file is refused.
- **Accounts are never guessed across banks.** A file finds its account by bank and
  number (`number:<bank>:<last4>`, the same from a CSV or a Quicken file), Tangerine's by
  file name too, else the one account already holding its rows; otherwise it's a new
  account, or for a set-up CSV a question. Tangerine labels every bank account SAVINGS in
  its OFX/QFX files (chequing too): ACCTTYPE isn't trusted for Tangerine.
- **A file's own balance (OFX LEDGERBAL) replaces any balance as old or older**: a
  balance typed in during the day misses what the bank adds later that day. Where it came
  from is kept (`accounts.anchor_source`: `file` or `typed`). A typed one gives way to a
  file's without a word, and that file's balance is where the **balance check** starts
  (`accounts.check_from`, an import). Each later file's balance is checked against it **by
  what arrived, never by date** (`ledger.balance_difference`, issue #43): the newest balance
  − the one the check starts from − the bank's transactions that arrived since (in a later
  import, up to the one with the newest balance, or in a later file ending by then; deleted
  ones don't count) − the balance adjustments you kept since. Card files bring charges dated
  before they posted, so by date a card looks off after most downloads. **Older history doesn't
  count** (issue #136): a row dated before the starting file's first day, in a file that starts
  before that day too (filling in the months before), was in the starting balance already. A
  file's first day is the one it says it covers from (`imports.covers_from`, a Quicken file's
  `DTSTART`; one after its own balance's date says nothing), else its first row's date, else
  its balance's date. Not the first row's date when it says: a card file covers the days things
  posted, so it has charges dated before its first day, and a charge dated before it that posted
  after its balance comes in a later file that starts on that day too, and counts. **Nor does
  what a starting file that stops early had** (issue #146): a download of a past date range lists
  rows up to the range's last day, with the bank's balance on the day it was made. A file's last
  day is the one it says it covers to (`imports.covers_to`, a Quicken file's `DTEND`, midnight
  being the end of the day before), else its last row's date; the starting file's is its
  balance's date at the latest, and that date when it doesn't say (not its last row's: a second
  download the same day would miss what went through in between). When that's before the
  balance's date, a later download ending by that date counts nothing dated after that last day
  (nothing at all when it starts after it); for chequing and savings, a row dated in between
  counts from no download, and one dated the balance's day only once a download covering that
  day and ending on it has come in. A card goes by its downloads' days only (#158: one with only
  closed statements). Where a download may be missing goes by the days files say they cover too,
  and after the newest one up to the newest balance's day. An older
  file's own balance is only compared by date, in its note (chequing and savings). What's left waits in
  the Inbox as a **balance adjustment** (hint `adjustment`, payee "Balance adjustment") dated the
  newest balance's date, so the budget's starting balance stays put: no guess, never in Accept
  all, never a transfer's other half or a copy of a bank's row (`transfers.find_counterpart` and
  `make_transfer`, the importer's and `cross_kind_pairs`' matching skip it; the one exception is
  below, for Check balance…'s). It's worked out from scratch after
  every import into the account, Remove import and a merge (`Inbox.check_balance`): it shrinks,
  or goes, as the missing transactions arrive, and Remove import puts it back. Every import keeps its file's
  balance (`imports.file_balance_*`), whether or not it became the account's, so Remove import settles the
  balance and the check's start again from the files still imported, as if the removed file had never come in
  (issues #151 and #169). A balance you typed that the removed file had replaced (or one from before version 8)
  comes back unless a file imported after you typed it has a balance as new: only such a file takes its place, for
  the balance and the check's start, even a file imported earlier with a balance for the same day doesn't (decided
  on #169). **After Merge into…
  the check works as if the copy's files had gone into the account in the first place**, whichever
  balance wins (issue #147): it carries on from whichever account's check started first, so both
  accounts' waiting balance adjustments are worked out again as one and a gap neither has stays; a
  transaction both had counts from the file that brought it first (the one kept takes the copy's
  import when that came first; one seen in a different kind of file keeps its own, or the next file
  of its kind would bring it in again); the other account's Check balance… adjustments that the
  winning balance is as new as are taken over. When the winning balance isn't checked (typed, or a
  file's from before 1.4), the app's balance adjustments the other account had waiting, dated on or
  before it, go, as for Set balance (`ledger.adjustments_a_merge_ends`). Once you've
  categorized it, it's yours: when its money arrives, the app's new one cancelling it out asks
  "The $300.00 your balance adjustment stood for has arrived: remove the adjustment?" (Remove it /
  Keep both, `Inbox.remove_adjustment` / `keep_both`). A different balance typed with Set balance
  ends the check: the next file's balance is taken as it is and starts it again. It stands for
  everything, so the app's balance adjustments waiting for the account go (`Inbox.drop_adjustments`,
  issue #137); yours stay. **Check balance… (`reconcile`) doesn't end the check** (issue #137). Its
  balance adjustment ("To match the balance the bank shows") stands for what's happened since the
  newest file's balance and remembers the newest import that set the balance then
  (`transactions.after_import`, schema 10). The check leaves it alone until a file whose balance is
  as new as it comes in after it, which takes it over (`ledger._TAKEN_OVER`): the app's becomes the
  check's own (it goes, or stays as what that file doesn't explain); one you categorized counts as
  kept, so its money arriving asks. The file a check starts from takes over every balance adjustment
  inside its balance from before it came in (a typed balance, or a file's from before 1.4, replaced; a
  check started again by Set balance or Remove import of its file; or the other account's at Merge
  into…): the app's are worked
  out again, and one you categorized counts as kept, so it asks the same way (`ledger._IN_START`). The
  bank's row of the same amount
  within 3 days still takes its place as for a transaction you added by hand, keeping your category,
  with the bank's name. Whatever the day, Check balance… changes the balance after everything
  imported and never the days before: dated the day of a file's balance (a Quicken file's is
  usually its download day), it comes after that balance (`ledger.account_balance`); on the day of a
  typed balance, the bank's balance becomes that day's. Remove import of the file that took one
  over doesn't bring it back (accepted on #137). The balance the app already has for
  that day changes nothing (`set_balance`, issue #135): onboarding's 3. Balances saves every box,
  and a file's balance left as it is keeps its date and its check, with no undo step. A file's row
  there says which day its balance is for ("Balance on Sep 15, 2026, from your file", `accounts`'
  `balance_date`), and an amount changed there is a typed balance for that day. Any other row is
  today's, like one without a balance ("Balance · transactions up to Oct 5, 2026"), a balance you
  typed on an earlier visit too (issue #143): onboarding starts again at step 1 on every launch until
  it's finished. An
  import's balance note (`imports.balance_note`) shows in its toast and in Accounts → Imported files.
  It's worked out once the import is done, its balance adjustment worked out again (issue #138): only
  then is a balance the file states for a day (an older file's own, a set-up CSV's before its first
  row, `importer.stated_balance_note`; chequing and savings only, as a card's files date purchases,
  which post later) compared with the app's for that day, and when the money of a balance
  adjustment you kept arrives it says what the Inbox asks ("The $300.00 your balance adjustment
  stood for has arrived: the Inbox asks whether to remove it").
- **A card file's signs are settled at import, when the account is known** (`importer._flip`,
  `_positive_balance`, `balance_questions`). Charges negative and a balance above zero is a card in
  your favour for most banks and what you owe for some. With a balance in the account, the sign that
  agrees with the app's own balance for that date (this file's rows counted) wins; neither agreeing is
  a real difference, kept as the file wrote it. An account with no balance yet asks once ("Is $120.50
  what you owe…", `needs: 'balance_sign'`; not during onboarding, where the balance is read as
  written) and remembers the answer (`account_sources` keys `signs:<id>:…`). *In your favour* changed
  on a file's row on 3. Balances is remembered the same way (`importer.remember_positive`, issue
  #143): unticked where the box showed in your favour, for a file balance read that way, its later
  files are read as what you owe even when their balance disagrees with the app's (a gap), not as
  written; ticked where it showed owing, as written again. Changing only the amount remembers
  nothing, and neither does a row you typed (what the bank shows now: a payment can really change
  its sign). Whether a file writes
  purchases as positive is decided once per account: by rows the account already holds, then the
  earlier decision, then how the file looks.
- **An update never changes a setting a copy uses** ([ADR 0007](../docs/adr/0007-an-update-never-changes-a-setting-a-copy-uses.md),
  issue #166; 1.0.5 switched copies with no Overspending saved from Next month to This month
  without a word). A default is only for a new copy (`settings.DEFAULTS`) or a new budget
  (`BUDGET_DEFAULTS`, written as `db.py` makes the database). The first launch of 1.4.1 writes
  `settings.json` out whole with what the copy was using: a value it had stays, a missing one
  takes what it ran on (`RAN_ON`, `BUDGET_RAN_ON`: This month for Overspending, Carry over when
  1.0.3's switch was on), and Overspending and Usual's months move into the budget
  (`settings.move_into_budget`, at every launch for a budget without them). `settings.json`
  keeps the two at its top level as they were at the move, never changed after: 1.4.0 reads them
  there if someone goes back a version, and a backup from before 1.4.1 restored on that Mac gets
  them; on a Mac that never ran an older version, This month and 3. Settings it doesn't know (a
  later version's) are kept as they are. Never change `RAN_ON` or `BUDGET_RAN_ON`; a new setting
  goes into `RAN_ON` with the value that keeps what copies did before it existed.
- **A budget comes over from another app two ways**
  ([ADR 0010](../docs/adr/0010-an-ai-assistant-sets-up-a-budget-through-a-setup-file.md), issue #212):
  YNAB's and Actual's exports, read by the app itself (`old_budgets.py` for the plan, importer.py
  for the transactions), and anything else, or YNAB's targets, through an AI assistant's setup file,
  never the budget itself. Setup asks "Coming from another budgeting app?" (three rows: YNAB or
  Actual Budget, which leads to 1. Files with a notice; Another app or a spreadsheet, the assistant;
  No, start from scratch), only while setting up, once a new budget is started in its folder (not
  after Open my budget), and at every launch until setup's finished, unless categories have come
  over (meta `brought_over`, from either way). **The one rule** (`service._bringing`, "yes", "ask" or
  "no"): while setting up, an export (or a setup file) brings its categories and amounts when the
  budget has no category of yours; with categories of yours (the starter set, ones you made, an
  earlier import's) it asks first, "Use YNAB's categories?" ("Use your setup file's categories?"):
  Use them replaces yours (Start over's removal, `_remove_yours`, then the bring-over, one big step
  "Bring over from YNAB", undo text "YNAB's categories are deleted, and yours come back."); Keep mine
  only teaches payees (a setup file is set aside: its folder to the Trash). `import_files` answers
  `ask_replace` and imports nothing until it's called again with `replace`; `look_for_setup_file`
  answers state "replace". An export from the app categories already came over from (`brought_over`'s
  `from`, by name in any case; "Actual" is Actual Budget) only teaches, never asking: "Learnt 12 payees
  from YNAB" (payees, each once). After setting up an export only teaches, never asking. What a step
  did is a notice on the screen it lands on, and a toast too only when it has Undo (`saidWithUndo`). An export with a plan goes in with its payee learning as one big step
  (`_bring_exports`); without one (YNAB's All Accounts export, Actual's CSV) it makes the categories
  its transactions name under the same rule. The assistant gets only `Set up with AI` in the budget
  folder; budget_folder.py never looks inside it (it reads only `*.inab` at the top, and moves only
  `Backups/` and `Imported Files/`). A plan, from a file or an export, goes in as one big step
  ("Undo Bring over from YNAB? The categories brought over from YNAB are deleted."): its groups and
  categories in its order, after groups of yours and before the cards', each one's Budgeted and
  note; a group or category of yours with the same name is the one used (a category moves into the
  file's group, shown); a name of the app's own (a card's payment category, a category in Income, a
  group of the app's) is a setup file's problem, and an export steps around it. Its months'
  Assigned, Spent and Available wait in meta `brought_over` until Start budgeting: with the budget
  start S, F is the first month that's S or later; F gets what each category carried in
  (Available − Assigned − Spent, a negative counting as $0.00) plus its Assigned, each later month
  its own Assigned, future months included; S up to F gets nothing (Catch up fills them). That
  write clears ⌘Z (issue #42's class: undoing Bring over would delete categories with money in
  them). Once setup's finished, or categories have come over, a setup file is ignored.
- **Learning only uses `status = 'done'` transactions** (plus examples from YNAB's and Actual's
  exports). Rows waiting
  in the inbox never teach the app anything, and count in no category: no tentative
  category, Spent/Usual/the budget only count `status = 'done'`
  ([ADR 0002](../docs/adr/0002-inbox-items-count-in-no-category.md)). The inbox's "Accept
  all" uses each item's `guess` (`Inbox.view`, from `learn.guess()`: never an e-transfer,
  a question or one you sent back).
- **What you decided stays decided** ([ADR 0005](../docs/adr/0005-what-you-decided-stays-decided.md)).
  Who decided is a fact: `transactions.by_you`. Yours: what you categorize (one, a group,
  Accept all), split, mark as a transfer or Not a transfer, send back, or add by hand.
  The app's: what an import or the re-check categorizes, and what removing an import (or
  a merge) leaves to decide again (`Inbox.ask_again`). Nothing the app does on its own
  changes a transaction that's yours: the re-check skips it, and `find_counterpart` never
  pairs with it (a half arriving for one you categorized waits in the inbox: "Looks like
  the other half of…"; Transfer pairs them). Not a transfer sends both halves back to
  wait, never paired again.
- **A transfer with an account kept by hand gets its other half from the app** (issue #75,
  [ADR 0006](../docs/adr/0006-the-other-half-of-a-transfer-kept-by-hand.md)). Kept by hand: the
  Wallet, or any account no file has brought transactions to (`ledger.kept_by_hand`: no import,
  no row from a file, no `account_sources` key). Marking a transfer with one (Transfer…, from
  either side) pairs it with the opposite amount there within 10 days, else adds that half
  (`Inbox.mark_transfer`): a transaction added by hand, paired, yours, hint `added_half`, the
  same payee and date; one ⌘Z removes both, no question first; the toast says "added to
  Wallet". It only exists because of the transfer, so whatever ends the transfer takes it away
  (`Inbox._let_go`): Not a transfer from either side ("removed from Wallet"), a category or a split
  on the other half, marking that one with another account, deleting it or removing its import, a
  merge putting both in one account. Deciding about the half itself (a category, a split, another
  other half) makes it an ordinary one of yours (`_adopt`); the bank's row taking its place (the
  account's first file, within `transfers.MARK_WINDOW_DAYS`, 10, not `importer.MANUAL_DAYS`: a
  transfer to another bank can post days later), or a merge giving it the bank's row's ID
  (`ledger._drop_copy`), makes it the bank's; Remove import of that file puts it back as the app's
  half while it's still the transfer's, else as yours (`Inbox.put_back`; `_adopt` clears what
  `before_file` remembers too). Accounts that get files wait
  for theirs, and a closed account gets nothing new. The app's own guesses (an import's "its
  other half isn't imported yet") still wait.
- **`reason` is only text to show; no code reads it back.** "Charged you again",
  "Matched to X (similar name)" and "You sent this back" are worked out each time
  (`subscriptions.charged_when_it_shouldnt`, `payee_keys.how = 'similar'`, `by_you`). A
  balance adjustment's item shows its own (written again at every check: the bank's balance
  that day and where a download may be missing).
- **A recurring charge's price follows a charge only when it first arrives** or when you
  choose "New price for…"; the re-check never changes a price. Its category likewise:
  moving a recurring charge to another category only sends the charges that arrive from
  then on there; its past charges stay where they were (issue #29).
- **Subscriptions have a price type** (`subscriptions.pricing`; shown to the user as "Same Price",
  "Same Price, Different Currency" and "Fluctuates Every Time", their wording): `fixed` (exact price ±2¢;
  any other price from that payee is a question: "new price for X, a new subscription, or
  a one-off?", because Apple bills several things under one name), `currency` (billed in
  US$: a wobble within 6% of the old price is the same price, not a change; set automatically from the
  card's "Foreign Currency Spend" tag or repeated drift of a few percent: prices you chose with "New price for…" never count), and `varies` (a power bill: any
  amount from that payee; the page shows the typical amount and range). Detection
  suggests `varies` for a once-a-month payee whose amount moved at least twice.
- **Optional end date** on a subscription: a charge after it (or after it was marked
  cancelled) goes to the inbox with a "charged you again" warning, worked out each time:
  reactivating it or moving the end date clears it, and its waiting charges are re-checked.
- A charge more than 3× the payee's biggest past charge, and over $10.00 (`learn.UNUSUAL_FLOOR`: pocket change
  from a $2 payee isn't a question), always asks: its own item, no guess (so not in Accept all), even for a
  mixed payee or a "Fluctuates Every Time" bill (`learn.unusual`, checked first for a tracked charge in
  `Inbox._settle`). Money in counts too.
- **The updater is the only network access.** No HTTP server in the app (the dev preview
  is a separate script), no analytics, no CDNs or remote fonts. (Settings → Release notes
  opens GitHub in the browser; the app itself doesn't fetch it.) The CSP in `index.html`
  sets `connect-src 'none'`. A future Tangerine sync would be the second network access:
  it must be our own code (see Roadmap).
- pywebview exposes every public attribute of `Api` to JavaScript; keep internals behind a
  leading underscore. The window's calls run on the main thread (`THIS_COMPUTER.on_main_thread`;
  `AppHelper.callAfter` on a Mac).
- **Nothing holding the budget waits on the window's thread**: not a request in its turn, nor a
  look at the budget folder (`_folder_round`). A log-off or shutdown quits on that thread, and backing up
  and saving wait for both: with a turn held across a file dialog, the app never answered Windows
  ("This app is preventing shutdown"), and the forced close lost the backup and the save (the review
  of 1.5.0). A file or folder dialog is opened outside any
  turn (`Api.choose_folder`, `service.CHOOSING_REQUESTS`); `on_main_thread` only queues; the
  watcher tells the page outside its round. `scripts/tests/test_backups.py` quits every way with a
  file dialog open.
- Every user-facing change should be undoable: wrap it in `db.write("Short label")`.
  Background imports aren't undoable (they're removed from Accounts → Imported files).
  ⌘Z here means Ctrl+Z on Windows too.
- **An import or a re-check that changes something clears ⌘Z** (issue #42): undoing an
  earlier step would replay its SQL over what they changed (deleting an account took the
  rows an import had just put in it). `db.write()` without a label watches for a change and
  clears the undo log; `keep_undo=True` is only for a change no step's undo can trip over
  (folding a group, a note as it's typed, a file you said not to import, a meta flag,
  finishing onboarding). **Big steps ask first when undone with ⌘Z**: adding, deleting or
  merging an account, a group or a category; Add starter categories; Remove import; Learn
  from Actual (the re-check after it is part of the step); Accept all; Catch up past months;
  changing the budget's start month. Each calls `db.big_step("What undoing does.")` in its
  write; the page asks "Undo Add account Savings? Savings is deleted." (Undo / Cancel) from
  `undo_step`, then undoes exactly that step (`undo(step)`). Small steps (a typed amount, → and
  ←, Move money, renames, Hide/Show, categorizing, editing or splitting a transaction, payee
  and recurring charge changes) undo straight away. The Undo in a step's toast never asks: it
  undoes the step the toast is about, or says "That can't be undone any more" (so does an undo
  that fails; its step is dropped, and ⌘Z never gets stuck). A toast after a change that
  changed nothing has no Undo: the step ⌘Z would undo next is something else you did. ⌘Z does
  nothing while a pop-up is open (its question would replace the pop-up), nor while the
  category picker list is open or during a drag. **With the category pop-over or a Spent list
  open, ⌘Z and a toast's Undo work** (issue #139; a big step's question opens on top of it, and
  Cancel changes nothing): the pop-over is then drawn again with what's true, where you were
  scrolled and back in your box, what you'd typed saved first, or it closes when its category
  or group is gone (`redrawAfterUndo`). During onboarding its category list is drawn again.
  **A change aimed at something that's gone** (a category, group, account, transaction,
  recurring charge, payee or import) says "That category no longer exists." and so on, changes
  nothing and has no Undo (`service._existing`): it said "Saved", or its toast's Undo took back
  the step before it.
- On Windows the repository may be in OneDrive: `scripts/build-windows.sh` builds in
  `%LOCALAPPDATA%\I Need A Budget-build`. The maintainer's Windows PC runs Python from the
  Microsoft Store, whose registry writes are kept in a copy of its own: what the app run from
  source keeps in the registry isn't what `reg query` (or the installed app) sees.
- `~/Documents` is iCloud-synced on this machine; `scripts/build.sh` builds in
  `~/Library/Caches` and runs `xattr -cr` before signing. One build at a time from any
  checkout or worktree (`scripts/build-lock.sh`, taken by build and install), with its own
  PyInstaller cache: other projects on this Mac build with
  PyInstaller `--clean`, which empties the shared one.

## Budget rules (summary; budget.py has the detail)

Ready to assign starts as the cash in chequing/savings when the budget starts; income
adds, assigning takes. Overspending is paid for the way the budget's **Overspending** setting
says: **Next month** (a new budget's default since 1.4.1, issue #166; YNAB's and Actual's rule,
and the app's before 1.0.5) takes it out of next month's Ready to assign; **This month** takes
it out in the month it happens, so Ready to assign is always money really there (the
maintainer saw Ready to assign at about twice what was in the bank under YNAB's rule and asked
for it in 1.0.5; it was the default from 1.0.5 to 1.4.0, and budgets from then keep it); **Carry
over** leaves it in the category below zero next month. The first two reset the category next
month. In 1.4.1 the maintainer made Next month the default again: with This month, assigning to
a category already overspent in cash left Ready to assign as it was (it had come out already),
which read as broken. Don't switch the default back without asking them. Ready to assign + Σ positive Available −
overspending not taken yet + money in waiting in the inbox == cash, and the Budget page
shows that line under it ("= $X in Chequing − $Y in categories − $Z waiting in the
Inbox", flagged if it's ever off). Money out waiting in the inbox has already come off
Ready to assign; money in waits until it's categorized (it may be a reimbursement). With This month, covering
overspending costs nothing (Assign money… counts it as `covered`) and covering it from
another category gives Ready to assign that much back. Card spending from a funded category moves that money to the card's
payment category; uncovered card spending is new debt instead. Paying the card from
chequing spends the payment category; old debt is paid down by assigning to it. Refunds
and reimbursements go back into the category they came from. **Usual** ("usually ~$X"
on the Budget page; it was "Needs", which the maintainer read as the budgeted amount) is
the average of what a category actually spent in the 3/6/12 whole months before a month
(`budget.usual_spending`: from every month with data for all accounts, before the budget
start too, and from the category's own first spending, so a new bill isn't averaged
with months it didn't exist). **A new account doesn't count** there (`Figures.coverage`,
issue #83): one whose first transaction is within a month of when it was added
(`accounts.created_at`), or later, has no older history to miss, so Usual, the Dashboard's
whole months and its "above usual" marks stay. That's one added after the budget was set up,
or one kept by hand whenever it was added (decided 2026-11-09: no download can be missing from
the Wallet, so the half #75 adds to an empty one doesn't hide every Usual). Onboarding's
accounts that get files always count (a card with a month downloaded really is missing
history): `finish_onboarding` keeps the newest account as meta `last_onboarding_account` (an id
`ledger.create_account` never gives a new account: SQLite would reuse the top id of one deleted
or merged away), and
a budget set up before 1.4.2 has every account it had then counted as onboarding's
(`db._migrate`, written once). While setting up, every account counts. An old account added
late with only recent transactions counts as new (the accepted cost).

## The Docker edition

`scripts/docker/` serves the same page and engine to a browser from a container (ADR 0011):
`server.py` does what `main.py` does, and `bridge.js` stands in for pywebview's bridge. A change to
what `main.py` does for the page updates the Docker edition in the same pull request.

## Releasing

- A release means the whole **Release checklist** in docs/DEVELOPMENT.md, every time.
- **`VERSION` is the version the next release will have** (in `Application Files/main.py`),
  set by the PRs themselves, so merging is all the maintainer does. The first PR after a
  release raises it (1.0.1 → 1.0.2 by default, 1.0.x → 1.1.0 only for a change big enough
  to deserve it); the PRs after it leave it alone until that version is released, so PRs
  made side by side don't clash on it. A PR that changes nothing in `Application Files/` leaves it
  alone. 1.6.0 came out on 2026-12-02 (#212, bringing a budget over), so the first PR after it
  raises it to 1.6.1. Never leave the bump for a separate PR after the merge.
- **A release goes out on the maintainer's word** (decided 2026-12-03; from 2026-11-09 it was only
  when they said it was ready, as bugs kept turning up). Telling a chat to merge a PR ("merge PR
  220") is the go-ahead to merge it and release; "release" is the go-ahead for what's merged
  already (a fix chat merging its own PR after its review releases nothing); "merge, don't
  release" holds a PR back. A merge on GitHub's website, a finished list or every session being
  done is never the go-ahead, and a PR that changes nothing in `Application Files/` merges
  without a release. Then Claude starts the Release workflow
  (`.github/workflows/release.yml`, issue #190) from a computer that has `.git-denylist` (today
  the Mac): `gh workflow run release.yml --ref main -F notes=@NOTES.md`, the notes written
  outside the repo and checked with `scripts/hooks/privacy_check.py --need-denylist` first
  (GitHub's machines can't check private words), covering every PR merged since the last release.
  It builds, signs and checks both apps on GitHub's machines and publishes once every check
  passed, with no Approve (dropped on 2026-12-03, ADR 0009: one step too many). Claude checks
  what it published and tells the maintainer. The maintainer never builds. Installed copies only
  update when a release is published on GitHub.
- The repository is **public** (it was private at first). It's
  **GPL-3.0-only**, the maintainer's choice, made knowing the GPL allows selling: what
  they want is that nobody builds a closed product from it. `docs/NOTICE` is a section 7(b)
  attribution term. No contributor agreement (their call): contributions come in under the
  same GPL. The license reaches every copy:
  - Every source file has `SPDX-License-Identifier: GPL-3.0-only` in its first lines
    (after a `#!` line; an HTML comment after the doctype). `scripts/tests/test_licenses.py`
    fails on one without it, new files included.
  - The app carries `LICENSE.txt`, `NOTICE.txt` and `Third-party licenses.txt` in
    `Contents/Resources` on a Mac, `_internal\` on Windows (the spec adds them; the installer
    puts copies beside the `.exe`). The last is written at build time by
    `scripts/third_party_licenses.py` from the packages whose modules PyInstaller
    collected, plus PyInstaller (its launcher) and Python (the docs' license page, which
    covers OpenSSL and the rest Python incorporates). A bundled package with no license
    file stops the build unless its metadata says MIT (then it gets the MIT text) or its
    text is in `GIVEN`.
  - Finder's Get Info says "© 2026 DigitalN. Free software under the GNU GPL v3."
    (`NSHumanReadableCopyright`; it said "Private. Not for distribution." until 1.3.1), and
    so does the `.exe`'s Properties → Details (its version resource's `LegalCopyright`).
  - Settings ends with "© 2026 DigitalN · Free software under the GNU GPL v3, with no
    warranty · License"; License opens a read-only copy of the app's `LICENSE.txt` in the
    default text app, TextEdit or Notepad (saving into the app itself would break its signature).
  The updater asks
  GitHub anonymously, or with a token when there is one (saved from Settings, in the Keychain
  on a Mac or Credential Manager on Windows, or the GitHub CLI's login, `gh auth token`). Settings shows the token field
  only when GitHub refused this copy (`needs_access`): it would if the repository went
  private again.
- Ask once before anything on GitHub (pushing, opening a PR, publishing a release), then
  do all of it. Check each step's result before the next one that can't be undone.
- Releases are signed on GitHub ([ADR 0009](../docs/adr/0009-both-apps-are-built-and-signed-on-github.md)):
  the Mac app with the maintainer's Apple Development certificate (team `XT4LT7MS6Y`;
  installed copies refuse updates from any other team; no Developer ID or notarization), the
  Windows installer with our own Ed25519 release key. Both are secrets of the `release`
  environment, which only a run started on main reaches; every other run is a dry run with
  throwaway identities.
- Releases have the `.dmg`, `I-Need-A-Budget-<version>-Setup.exe` and its `.sig`, nothing else.

## Testing on the maintainer's Mac

- Their real copy runs from `/Applications` with real data. Don't quit it, reinstall it
  or touch `~/Library/Application Support/I Need A Budget` or their budget folder without asking.
- Say so before opening windows on screen for a test. For the built app, launch a copy
  against a throwaway folder: `open -n --env INAB_DATA_DIR=/tmp/x "/Applications/I Need A Budget.app"`
  (and point `downloads_dir` in that folder's `settings.json` somewhere harmless, or the
  watcher will import from the real Downloads). Its budget folder is a throwaway too: Start a new
  budget in the one it suggests (`/tmp/x budget folder`), never Open my budget on the real one.
- After testing, quit test copies and delete their folders, budget folders included.
- To try the interface on real data: copy the database with SQLite's backup API (read-only
  source) into `~/Library/Caches/I Need A Budget-preview/`, write a `settings.json` there
  whose `downloads_dir` is an empty folder (the preview sets `<data>/downloads` itself if there isn't one, and refuses `~/Downloads`), run the `preview` launch entry, and delete the
  folder afterwards. The preview loads `service.py` once: restart it after Python changes.

## Testing on Windows

- The maintainer's PC has no real copy or data. Install a build (`scripts/build-windows.sh`, or
  a Tests run's `Setup.exe`) with `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART`, which doesn't open
  it, and start `%LOCALAPPDATA%\Programs\I Need A Budget\I Need A Budget.exe` only with
  `INAB_DATA_DIR` set to a throwaway folder whose `settings.json` points `downloads_dir` at an
  empty folder. The Start menu entry, opened from a shell with that variable set, reaches the
  same copy (the one-copy lock is the data folder's). Start a new budget in the budget folder it
  suggests, `<throwaway> budget folder`.
- Two computers are two copies, each with its own `INAB_DATA_DIR` and `INAB_COMPUTER`, opening
  one budget folder: they can run at once. That's two copies on one PC, not a sync tool: OneDrive's
  delays and conflict copies are only seen on two real computers.
- To drive the real page, start it with
  `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9333`: DevTools' protocol on
  localhost then evaluates script, sends real mouse and key events and screenshots the page alone.
- Afterwards: the install folder's `unins000.exe /VERYSILENT`, the throwaway folders (budget
  folders included), and
  `reg delete "HKCU\Software\I Need A Budget" /f` (the window's frame).

## Git

- Work on a branch, not `main`. When the work is done, ask once before pushing it and opening the
  pull request; merging is on the maintainer's word: they merge on GitHub, or tell a chat to
  merge it, which releases too (see Releasing).
- Commit titles say what changed, never the version (not "1.2.5: …"): GitHub shows each
  file's last commit title beside it, and the version is already in `VERSION` and the tag.
- The pre-commit hook must stay on (`git config core.hooksPath` → `scripts/hooks`).

## Decisions already made

Don't undo these without asking:

- Data in by **auto-import from Downloads**: recognised bank files are imported when
  they appear (or at launch) and moved into `Imported Files/`. Dropping files on the
  window also works (there's no Import files button: the maintainer removed it).
  YNAB's and Actual's exports are only learnt from, never moved, and only from onboarding's
  1. Files, a drop or Settings' Learn from YNAB or Actual Budget: the watcher never looks inside a zip.
- **A bank file for an account the app hasn't seen asks** "a new account, or one you
  have?" (a replaced card has a new number) once the budget is set up and there's an
  open account of the same sort (card or bank) it could be. Dropped files ask straight
  away; files from Downloads wait at the top of the Inbox ("Don't import" ignores them).
  The answer is remembered by the file's account number. Its drop-down offers every
  open account, the file's sort first: what a file says it is can be wrong (Tangerine's
  card QFX once read as chequing and the card wasn't offered). During onboarding every
  account is simply created. A card file whose balance is above zero but whose sign the
  app can't read also asks "What I owe / In my favour" in this same pop-up, so declining
  leaves no account behind (issue #126).
- **Any bank, not just Tangerine.** Quicken/Money/QuickBooks files are suggested
  wherever the app explains downloads (they need no setup and carry the balance). Other
  CSVs are **set up once** in a pop-up (columns, date order, money out sign, account);
  the layout is remembered by header and the account by file name with dates removed, so
  the next file imports on its own and a new name only asks which account. Until then
  the file waits at the top of the Inbox ("Not a bank file" ignores it for good). A CSV
  you chose or dropped opens the pop-up straight away; one the watcher found shows a toast.
  A file that doesn't look like its name's account (`importer.csv_fit`, #50: a row is already
  there with the same amount up to 2 days away, as for the import) asks "Which account is X
  for?". **The account you pick in the pop-up is where that file goes** (issue #159), whatever
  its rows, even if it fits another account better; the next file with its name is checked
  again. The one exception: a card's file (its balance goes up as money goes out) can't go
  into a chequing, savings or Wallet account ("…like a card's. Pick a card account.", before
  anything is made), and "New account…" starts on Credit card for one, unless its name says line
  of credit and no card brand (a brand always wins). Otherwise the file's name decides the type it
  starts on, with the bank's own name taken out first (`withoutBanks`, issue #223).
- **The bank on an account is free text** with suggestions as you type (`banks.py`),
  never a fixed list: there are too many credit unions. New accounts are named "Bank +
  type" (editable, and Edit… changes name and bank any time); existing ones keep theirs.
- **An account imported twice** is flagged (Inbox and Accounts) and fixed with Merge
  into…: copies dropped (keeping your categories, notes, splits, transfers, bank IDs, and
  the files that had them), the rest moved, undoable. The newer balance stays (on the same day, the one an import would
  keep: a file's over a typed one, the later download), and the balance check carries on as
  if the copy's files had gone into the account in the first place (issue #147).
- **A used category or account can only be hidden or closed**, never deleted (deleting
  one sent its transactions back to the inbox and took its assigned money with it). No
  Merge into… for categories either (the maintainer's call, issue #29). Deleting a
  category you made (Delete… in its pop-over; ✕ in onboarding's list) always asks first:
  one never used ("Delete Gifts? It's never been used, so nothing else changes.") is
  deleted; a used one says what it's used by (`ledger.category_uses()`) and offers Hide
  (`deleteQuestion` in the page). Income and Interest & Fees can only be hidden, card
  payment categories neither. An empty group's ✕ asks too. An account's ✕ is only for
  one never used
  (`ledger.used_category_ids()`, `used_account_ids()`). A closed account keeps its history,
  stays in Net worth and in Cash while it has money, and isn't offered for imports,
  transfers or new transactions; Close account / Reopen account are in Edit…, and closed
  accounts are listed under Closed accounts on the Accounts page. A file that finds a
  closed account (by its number or file name) still imports into it, and it stays closed
  (the maintainer's choice).
- **Review inbox** instead of a register: only what the app isn't sure about, with one
  click / keypress per decision, same-payee items and shares of one shared expense
  grouped together. Categorizing one teaches the app and re-checks the rest of that
  payee, **except**:
  - **"One at a time"** on a group means exactly that: categorizing one never
    categorizes the others (`categorize(..., recheck_payee=False)`), not even a recurring
    charge's other charges: it still learns the category, which they then have as their
    suggestion and guess (issue #63). The inbox's way, they follow it (`Inbox._follow`).
    They're still the app's, so the next re-check (the next launch, an import) puts them in
    it, as it does with any payee's leftovers it's sure of (the maintainer's call, 2026-11-09).
  - **Outside the inbox** (the Transactions page, the transaction pop-up, the
    "Categorized automatically" list) a category change changes only that transaction,
    the same way: no payee re-check (the maintainer's call: a mixed payee like a warehouse
    store, food one week and household the next, must stay as they put it).
  - **A payee is just a name; e-transfers start with Always ask on**
    ([ADR 0001](../docs/adr/0001-payee-is-just-a-name.md)). Anyone you e-transfer with
    gets Always ask when first seen, so their e-transfers are never categorized without
    asking and never grouped; the last choice is only suggested. (The user hit this with
    several e-transfers to one person, each for something different.) Switched off, the
    payee is learnt like any other and found as a recurring charge (rent e-transferred to
    a landlord). Whatever the switch, an e-transfer (`hint = 'etransfer'`, on the
    transaction) is never in the inbox's "Accept all", and money in is matched to shares
    of a shared expense, never to refunds.
  - **Bank entries** (interest, fees, rewards: `payees.BANK_ENTRY_HINTS`) are never
    asked about and have no Always ask: each kind (its payee) goes where the newest one
    went, at first Interest & Fees or Income. Cash withdrawals and deposits aren't bank
    entries: they're learnt like any payee.
- **Categorizing a charge into a subscriptions category** (or one that charges on a
  steady rhythm) asks "What's this for?", from every page: name it to track it as a
  subscription or bill, or "Not recurring" to stop asking about that payee at that price.
- The inbox shows today's reasoning (worked out on each load), and **the re-check** runs
  at every launch, after imports and after you categorize: it categorizes the waiting
  items the app is now sure of, never yours.
- **A transaction you sent back** (cleared category, unsplit, Not a transfer) is its own
  inbox item, outside its payee's group and outside Accept all, still with suggestions,
  saying "You sent this back". "Categorized automatically" lists only the app's.
- **Inbox grouping is controlled by the payee's "Always ask" switch**: off, a payee's
  items are one group (even a mixed payee like Amazon, split with "One at a time");
  on, each is its own inbox item and never categorized without asking. Refunds and
  unusually big charges are always their own item, and so are questions (same payee?
  new price?), "charged you again" and anything yours. `learn.analyze()` suggests the
  group key; `Inbox.view()` gives the final one and the guess, and the page has no
  exceptions of its own.
- The inbox has a finder (search + a button per payee with counts) so nothing gets lost
  in a long list.
- **Payee clean-up with fuzzy matching** (store numbers, typos, truncation).
- **A budgeted amount per category** (`monthly_budget`), shown as **Budgeted**: the
  maintainer's word for it (never "Each month", which they disliked). Usual ("Needs ~$X") from
  *actual* spending shows when none is set, so it's right even when the user forgot to
  budget a month. Budgeted is a plan, not money: Assign money… tops a category up to it,
  counting what's already in it (carried in plus assigned this month). The maintainer
  once read "Still needs" as being asked to assign twice; the window shows Budgeted /
  Already in / Assign. Beside each Assigned box, **→** assigns exactly the budgeted
  amount and **←** exactly what it spent this month, undoably; each shows only when it
  would change something (→ not for a $0 budget). A card's payment category has no ←, ever
  (its Spent is card spending set aside less payments: assigning it set aside too much), and
  its → adds what isn't set aside yet ("Set aside what you owe, $900.00"; `owed_left` and
  `owed_assigned` from figures.py), so its Available reaches $0.00 (issue #166).
- **Assigned boxes:** empty when nothing's assigned (0.00 is only the placeholder: the
  maintainer kept typing into the middle of "0.00"); clicking into any amount box selects
  it so typing replaces it, also the box Return or Tab moved you to; another click in a box
  you've clicked into places the cursor. It's done on mouse-down, before WebKit places
  the cursor: cancelling the mouse-up (1.0.7–1.2.2) missed a box you were already in, and
  Chromium (the preview) hid it. Test clicks in both engines: WebKit, the Mac app's, and
  Chromium, Windows' (Microsoft Edge's WebView2; the preview in the browser pane is Chromium). A box
  saves when you leave it (Return, Tab, a click elsewhere), never when a redraw replaces
  it mid-typing. Redrawing the Budget page keeps the scroll position and the box you're
  in (it used to jump to the top after every save: `scrollIntoView` on the month strip
  scrolled the page too). **Math in amount boxes** (issue #28, `parseMoney`, no `eval`):
  any amount box takes a sum (`120+35.50`, `3*45`, brackets), shown as its amount once you
  leave it. In Assigned, Budgeted and Assign money…'s Assign column (`data-relative`) a
  leading `+ − * /` works on what the box had when you clicked in: Food at $120, `+50` →
  $170, `-20` → $100 (so `-50` in an empty box is still −$50). Anywhere else a leading
  minus is a negative amount. Escape in an Assigned box puts it back and saves nothing.
- **A card's payment category is money set aside, not paid**: it stays in the bank until
  a payment, so what you owe doesn't change. On the Budget page (issue #166) its **Available**
  is what's set aside less what you owe (`shown`, worked out in figures.py; past months by the
  balance at the month's end): below zero in **amber** (`pill owed`: still to set aside, not
  overspending), $0.00 when all of it is, green only for more than you owe (a card in your
  favour: what's set aside plus the credit); while the category itself is below zero it's
  overspent, red, like any category. Its **Budgeted** reads "owe $1,200.00 · $300.00 set
  aside"; Spent stays. Showing set-aside money in green read as spare money. The Debt Payments
  group's Available adds up what its rows show; the check under Ready to assign still counts
  what's set aside as in categories, since it's in the bank. Its pop-over shows You owe / Set aside / Not
  set aside yet, its lines say "Set aside for card spending in Food" and "Paid to the card
  from Chequing", and its total says "This month", never "Spent" (the maintainer read
  "Spent" as money already paid to the card).
- **The category pop-over** (click a category's name or its Spent figure) is wide and in
  the maintainer's order: this month's transactions (adding up to Spent: a split counts
  only its line; a card's payment category lists payments and the card spending moved in,
  from `budget.compute`'s `moved_from`), **Monthly Budgeted Amount**, **Subscriptions**
  and **Bills** (each only when it has any), Move money, Notes. Monthly Budgeted Amount is
  one section: the bars of what it actually spent, Last month, then Last 3/6/12 months and
  Recurring charges (each with Use), and the Budgeted field, saved as it's typed (no Save
  button); Notes also save as typed. Recurring charges is what the Subscriptions and Bills
  cards come to a month (`subscriptions.for_category`: the active recurring charges whose
  category this is, where their next charge goes, whether or not one has landed there
  yet). Clicking one opens its Edit… pop-up. The name at the top is a box: click it to
  rename the category (not a card's payment category, named after its card). At the
  bottom, **Hide** (**Show** for a hidden one) and **Delete…**. A group's Spent opens the
  same list for the whole group. Clicking a transaction opens it (it has a Category
  field) and the pop-over reopens with the change.
- **Categories are edited on the Budget page itself** (issue #29; there's no Edit
  categories… pop-up, the maintainer had it removed). A row's tools appear at once while
  the pointer is on that row and fade over 0.5 s when it leaves (a 60 px reach around the
  pointer was tried and was too busy): ⋮⋮ in the card's left margin (part of the row, so
  the pointer reaches it without leaving), and right of the name **+**, **✎** (a pencil, not the
  word "Rename") and, on an empty group, **✕**, which asks. + on a group makes a group
  above it, named in place, with a "New Spending Category" (2, 3… if taken) whose name
  you're then typing, selected: one undo step (`add_group(first_category=True)`). + on a
  category makes a category above it, named in place. ✎ renames in place. In place:
  Return or clicking away saves, Escape or an empty box cancels, a refused name keeps
  you in the box after Return. Drag by ⋮⋮: a category within its group or into another, a
  group among the others; saved on release, no Done. Pressing a group's ⋮⋮ folds every
  group's categories at once, before the mouse moves (waiting for it was hard to use), in 0.1 s (each group is its own `<tbody>`; the cells are wrapped
  so rows can fold), the held group staying under the pointer, so a long list fits. The
  page never scrolls while it folds (it did, and the top of the page slid into view, which
  the maintainer found unintuitive): the card keeps its height and the other groups close
  up around the held one. On release they unfold in 0.1 s too, the group staying where it
  was dropped; the page scrolls only if the group ends up out of sight; it flashes;
  groups you folded stay folded (`beginDrag`, also onboarding's list). A folded row has no
  height at all, borders included, and only the held group's heading is coloured: in
  WebKit each folded row kept its 1px line, leaving gaps (1.2.4). No text is selected
  while the mouse is down (`selectstart`; WebKit selected it despite preventDefault). Debt Payments (the
  cards' group) has ⋮⋮ and + too and moves like any group; Income never moves. A move that
  can't be saved goes back, and the list still unfolds (it once stayed folded). Nothing
  moves into or out of Income or the cards' group, not even within Income: the first
  category there is the app's own Income (`move_category`); the Income group isn't on
  the Budget page at all, so + on the last group is how a group goes at the bottom. **Show
  hidden (N)** under the table lists hidden categories, faded, until the page is left.
  No two categories share a name, nor two groups, in any capitalization; typing a hidden
  category's name offers "Show it again?", which brings it back into that group
  (`show_category`). An import's redraw waits while you drag or type a name.
- **Onboarding's categories step** keeps a list of its own (there's no Budget page yet):
  handles, ✕ that asks in a strip under the row, Add a category…, Add a group… (a group
  gets a "New Spending Category" there too). Its handlers are bound to an element made
  each time it's drawn: bound to the shared pop-up the editor was once in, they piled up,
  one more set per opening, so one Return added a category five times, and Return
  stopped working in other pop-ups.
- **There's always a way to a category of yours** (the maintainer set up 1.5.0 with none and
  got a blank Budget page: + is only on a row). Setting up can't finish without a shown
  category in a group of yours: Continue on the categories step stays and says "Add at least
  one category to continue." under the list, and `finish_onboarding` refuses with the same
  words. The Budget page with no group of yours (every one deleted, or a budget set up before)
  shows "No categories yet" with Add a group, made as + on a group makes one (above Debt
  Payments if there is one). Deleting the last one isn't refused: that empty state is the way
  back. The category picker with none of yours says "Add your categories on the Budget page."
- Budgeting is **as each paycheque lands** (Assign money… fills categories up to their
  budgeted amount, in order), not a lump at the start of the month.
- **Credit cards YNAB-style** (payment categories, paying down a balance), with room for a
  line of credit as a third, debt account.
- **Refunds and reimbursements go back to the category the money left from.**
- **Subscriptions page** that treats recurring charges (subscriptions and bills) as their
  own thing: named per price,
  own category, price changes, late/cancelled tracking, "charged again" alerts. New prices
  from a subscription payee always ask (see Key rules). A charge opened on the
  Transactions page has a Subscription line: Track as subscription… or Edit….
- **Window only, no menu bar item.** The close button quits the app entirely, like ⌘Q,
  without a "Quit?" question (the app opens fast enough not to need one). Both save the
  box you're typing in first (`quitWhenSaved` in the page) and ask only when they can't:
  a pop-up with changes or an entry that can't be saved: "You need to finish this before
  quitting" (with the reason for an entry), then Keep editing or Go back / Quit anyway / for
  a pop-up "<its own button> and quit". The maintainer's wording: "finish", never "save",
  which would suggest the rest might not be saved. Logging out or shutting down quits
  straight away. On Windows ✕ and Alt+F4 are the close button (there's no ⌘Q); logging off,
  shutting down, Task Manager and an installer's Restart Manager quit straight away, the
  backup made before Windows is told it may go on. When another app stops the log-off and the
  person cancels, Windows says the session isn't ending: the app carries on as it was
  (`main._quit_called_off`: not quitting, Downloads watched; the next ✕ asks the page again; an
  update the log-off kept for the next launch goes in at the next quit instead,
  `Updater.log_off_called_off`).
  A downloaded update installs on quit.
- **A backup at a quit after a change, into Documents** (issues #21 and #133,
  [ADR 0004](../docs/adr/0004-live-budget-stays-out-of-synced-folders.md)):
  `~/Documents/I Need A Budget Backups`, which iCloud Drive can back up; the live budget
  never moves there. One at a quit (the close button, ⌘Q, Restart now, quitting to
  install an update: before the update goes in) only when the budget changed since the
  newest one: opening the app just to look would add a complete copy every time, and
  skipping loses nothing (the maintainer: "Yes, skip them"; the log says
  `No backup made: …`). The newest one deleted by hand counts as a change, so the budget
  as it is always sits in some backup. At launch likewise (a crash, a power cut). Named
  with the date and time (`budget-2026-11-08-14-32-05.db`). Every one from the last four months is kept,
  before-upgrade copies included, and the newest from before today is never deleted for
  its age. With `INAB_DATA_DIR` they stay inside that folder. If Documents can't be
  written they go to the data folder's `Backups/` until it can. With a budget folder (1.5.0)
  they go into its `Backups/`, every computer's, named for the computer. **To restore one:**
  quit the app on every computer and copy the backup into the budget folder as
  `Budget.inab`, replacing the one there: it's an old save, so the first computer opened asks
  "The budget in the folder is older than this one" (Use it), and the others take its answer
  (ADR 0008). Without a budget
  folder (a 1.4 copy that hasn't chosen one): quit the app, delete `budget.db-wal` and
  `budget.db-shm` in the data folder if they're there, and copy the backup in as `budget.db`.
  (Until 1.3.1: one a day at launch, 14 kept, in the data folder's `Backups/`, which the first
  launch of 1.4.0 moves over.)
- "Eating Out" was renamed **Food** (Actual's old name still matches through `old_names`).
- **Update checks only at launch and on Check now**, never on a timer while the app is
  open (the maintainer's choice).
- **Auto-updates via GitHub releases.** The user may later give a separate copy to their
  spouse or a friend (separate data, same updates). The repo is public, so that copy
  needs no token. People install from
  the release's `.dmg` (README), never by building.
- **The window** opens at 85% of the screen the first time on a Mac, then the size and
  place it was left: AppKit's frame autosave (`main.WINDOW_FRAME_NAME`, kept in the app's
  macOS defaults, saved on every change), moved and shrunk onto a screen if it no longer
  fits one. The log says `Window <w>×<h>` at launch. On Windows likewise: 85% of the main
  screen less the taskbar, in its middle, the first time; then as it was left, maximized again
  if it was, kept in this computer's settings in the registry (`HKCU\Software\I Need A Budget`,
  value `Main window`: `x y width height[ maximized]`), saved after a move or resize, a maximize
  and at close. Its smallest size is the page's: pywebview's minimum there is the whole window,
  frame and title bar included. Appearance colours the title bar too.
- Budget can start months back; past months are caught up with one click ("Catch up").
- **Overspending** is a setting with three choices (the maintainer wanted to choose how
  the rollover works): Next month (YNAB; a new budget's default since 1.4.1, issue #166),
  This month (the default from 1.0.5 to 1.4.0: budgets from then keep it), Carry over (a
  friend coming from YNAB asked for it; it was an on/off switch in 1.0.3–1.0.4, and
  `settings.py` turns that switch into Carry over). It's the budget's own, kept in it (issue
  #153). Only cash overspending; card overspending is debt on the card whichever is chosen.
  Showing what This month covered as Assigned was offered and declined (2026-11-12).
- **Settings is kept short** (the maintainer's mock-up): Appearance, Import from
  Downloads, Overspending, Learn from YNAB or Actual Budget; updates, Release notes,
  Check now (GitHub access only when needed); the budget folder (Open, Move…, issue #189);
  Open buttons for the data, imported
  files and log folders; the license line under them. Budget start, the Usual ("needs")
  look-back and "fill monthly amounts" were removed from it on purpose.
- **No bill due dates, paydays or safe-to-spend**, ever: that isn't the envelope method
  (the maintainer's call). Money is in a category or it's Ready to assign.
- **The Dashboard** is the page the app opens on (always, after onboarding too), at the
  top of the sidebar. It absorbed "spending reports". Four figures, each opening its page:
  Ready to assign (with the check line), Inbox (count and money in waiting), Overspent in
  this month, Cash and what's owed. The months choice (3 / 6 / 12 / All, last whole
  months + this month "so far") sits above everything, scopes the whole page and is
  remembered (setting `dashboard_months`, not shown on the Settings page; the maintainer
  disliked it resetting). Two charts, drawn as SVG in the page (no library; colours
  `--series-1`/`--series-2`, checked for colour blindness on the card in both themes):
  **Net worth** (a bar per month-end: cash above zero, owed below, the net worth line;
  YNAB's style, the maintainer's pick over a daily line; this month's figure in the
  header) and **In and out** (Income and Spending bars per month, the table's figures).
  Both show the months chosen; a month before every account has data (a new one aside: see
  Usual) is faded with "Not every account has data" in its tooltip (Net worth once started at that month, so an
  account added recently made every months choice look the same). Then **Spending**: Income, total
  spending, and the category groups in Budget page order (closed every time the page
  opens; hidden categories only if they spent), months as columns. Figures are Spent's. A whole month at least **$25 and 25%**
  above the category's Usual for it is marked "above usual" (↑), never "overspent" (that's
  below zero); a closed group shows it on its total. Not marked: this month, months
  without data for every account, income. Clicking a figure opens its transactions. No
  by-payee report (the maintainer dropped it: e-transfer payees mix unrelated things).
- **The top of the repository is kept short** (the maintainer's call): `.claude/` (this file,
  `launch.json`), `.github/` (the Tests and Release workflows: GitHub only reads workflows from there),
  `Application Files/`, `docs/` (DEVELOPMENT.md, CONTEXT.md, NOTICE, ADRs,
  pictures), `scripts/` (tools, `First Time Setup.command`, `tests/`, `hooks/`),
  `.gitignore`, `LICENSE`, `README.md`. Nothing else goes there (CITATION.cff, a Build
  .command, `.gitattributes` and `pytest.ini` were removed). `scripts/` keeps its name:
  every copy's privacy hook is `core.hooksPath scripts/hooks`. Disk images are made by the
  Release workflow on GitHub's Mac (`scripts/make-dmg.py`), never in the repository (iCloud
  syncs it).

## Roadmap (future chats)

- **Sync with Tangerine** (deferred by the user): a window showing tangerine.ca where
  the user signs in themselves (PIN, 2FA), then the app reads transactions through that
  session. It must be **entirely our own code**: no third-party Tangerine libraries (the
  user's explicit requirement), no stored password. The CSV/OFX import stays as fallback.
- A line of credit account: any bank's CSV can be set up now. Balance transfers between
  debt accounts already work (no category changes).

## Known gaps

- Real Tangerine QFX/OFX files have been tried (that's how the SAVINGS label was found,
  and that its Mastercard's QFX is a bank statement: `CREDITLINE` with the full card
  number, so a credit line whose number passes the Luhn check is a card).
  RBC's CSV, other banks' OFX and the payee wording for RBC/TD/BMO e-transfers, payroll
  and bill payments are built from public descriptions and made-up files: check them
  against a real file when one turns up.
- Updating works: 1.0.0 → 1.0.1 installed through the updater on 2026-10-13. The 404
  handling changed in 1.0.2 (no release vs no access); it's unit-tested, not yet live.

## Interface rules

- Every pop-up has a ✕ top right that closes without saving (the `dialog()` helper adds
  it). Save with no changes just closes, with no "Saved" message.
- A key the page acts on (Escape closing a pop-over, a shortcut) calls `preventDefault`:
  otherwise the app's window passes it on, nothing takes it, and macOS plays its warning
  sound (it did for Escape on the category pop-over). `scripts/tests/test_page.py` checks Escape.
- A popover opened from a pop-up (the category list) is attached inside the open
  `<dialog>`: dialogs live in the browser's top layer, above anything else on the page.
  So is a message (toast) shown while a pop-up is open, or it's hidden under it. There's
  only one pop-up, so a question asked from inside one is a strip in it, not a second
  pop-up.
- Every clickable thing needs a handler: `[data-act]` buttons are dispatched by the
  document click handler (plus each page's action function), suggestion chips by
  `[data-pick]`. `scripts/tests/test_page.py` fails on a button action nobody handles. A button
  that silently does nothing is the worst kind of bug here: it happened once.
- Amounts and notes in side panels save as they're typed (debounced), no Save button.
- Copy is short and plain. The user trims explanations that don't earn their place;
  don't add paragraphs of help text to forms.
- **Test the interface with the mouse**, not only the keyboard, in the dev preview on a
  copy of the real data (see Testing), in WebKit and in Chromium (Windows' WebView2). Several
  bugs only showed up when clicking.
- **The page knows its system** (issue #185): `platform` in the app's info, "mac" or
  "windows" (`computer.this().name`; the page's `onWindows()`; the preview's `--platform` pretends). Keys are named the way it
  does: `undoKey()` (⌘Z / Ctrl+Z) and `returnKey()` (Return / Enter). On Windows nothing in the
  page mentions the Mac, Finder, the Keychain or ⌘; "on this computer" on both (`test_page.py`
  checks: a Mac word may only be the Mac's side of `onWindows() ? … : …`). Windows' fonts apply only on
  Windows (`:root[data-platform="windows"]`), so the Mac's stay as they were. A one-key shortcut ignores a key pressed
  with Ctrl, Alt or ⌘ (`withModifier`; AltGr types a character, so it's the key). On Windows the
  browser's own keys (F5, Ctrl+R, Ctrl+P, Ctrl+F, zooming, Ctrl and the mouse wheel) never reach the
  window (`keepBrowserKeysOut`), and scrollbars are thin. WebView2 tabs to buttons where WebKit
  doesn't: a button beside amount boxes that only the mouse uses is `tabindex="-1"`, so Tab goes
  from box to box.

## Working style

- When fixing a reported problem, think through the related cases and fix the whole
  class, so the maintainer doesn't have to report each one.
- The maintainer often adds requests mid-task: fold them into the work in progress.

## Tests

`python3 -m pytest` (scripts/tests/, all synthetic data). `scripts/tests/test_privacy.py` fails if the
working tree has anything from `.git-denylist` or a card-number shape. No test takes a real copy's
lock or mutex (`conftest.py`'s `real_copy` fails it): the real data folder's lock would keep the app
from opening, and while `RUNNING_MUTEX` is held Windows' installer and uninstaller won't run.
The budget folder's random test (`scripts/tests/test_budget_folder_random.py`) runs the seeds it
keeps (`FOUND`) plus 100 fresh ones per test; on GitHub's machines (`CI` set) 20 fresh ones, to stay
inside the 30-minute limit. `INAB_SEEDS` (and `INAB_STEPS`) override both.

GitHub runs the whole suite on macOS and Windows for every pull request into `main` or
`claude/cross-platform` and every push to them (`.github/workflows/tests.yml`, issue #186):
Python 3.13, the pinned packages, node for the page tests, no secrets. Both checks count: a
failure on either system fails the run (since #182 made the suite pass on Windows). GitHub's
machines have no `.git-denylist`: there the privacy checks look for card numbers, bank files and
databases only. The same run builds both apps to try (issue #187), unsigned: the Windows installer
and the Mac app zipped (signed ad hoc), downloadable from the run's Summary. Making the checks required for merging into `main` is the maintainer's setting
on GitHub: ask before changing it.

## Agent skills

### Issue tracker

GitHub Issues in `DigitalN/I-Need-A-Budget`, through `gh`. The repo is public, so issues
follow the privacy rule above. See `docs/agents/issue-tracker.md`.

### Triage labels

The five defaults: `needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`,
`wontfix`. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `docs/CONTEXT.md` (the glossary) and `docs/adr/` (decisions).
See `docs/agents/domain.md`.

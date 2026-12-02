# A budget comes over from YNAB or Actual through their exports, and from anything else through an AI assistant's setup file

Someone moving from another budgeting app had to build their categories again by hand, with
every Budgeted amount and the money already in each category. Setting up a new budget now
offers two ways to bring all of that over:

- **YNAB and Actual Budget:** the app reads their export itself, on this computer. It's exact
  and private, and needs no AI. YNAB's Export Plan has the groups, categories and each month's
  Assigned, Activity and Available (`Plan.csv`), and every transaction (`Register.csv`); Actual's
  export is its whole database, goal templates and notes included.
- **Any other app or a spreadsheet**, and a YNAB user who wants their targets too (YNAB doesn't
  export them): an AI assistant the person already has, one that reads and writes files in a
  folder they give it, like Claude. The app makes a folder called `Set up with AI` inside the
  budget folder and writes instructions into it (`Instructions for your AI assistant.md`,
  shipped in the app). The assistant reads the old app's export, spreadsheet or screenshots and
  writes one **setup file** there.

Both end the same way: the plan becomes the same shape (`setup_file.Setup`), and the app makes
the category groups, categories, Budgeted amounts, notes and Assigned amounts with its own code,
as one ⌘Z step. An export's transactions teach which payees go in which category. One rule keeps
the two ways from doubling up: an export brings categories and amounts only while setting up and
while the budget has no category of yours; otherwise it only teaches payees.

## Considered options

- **The assistant edits `Budget.inab`.** This was the maintainer's first idea: a file used
  once and thrown away looked like one step too many. But `Budget.inab` is the save the app
  puts in the folder, not the budget it works on (ADR 0008). An edited one keeps this
  computer's save stamp, so the app takes it for its own last save and ignores it, then saves
  over it with the next change: the first bank file imported. The app only takes in a changed
  `Budget.inab` as another computer's save. The assistant would have to fake ADR 0008's
  version counts, and a slip would show a brand-new user "This budget changed on two
  computers". The instructions would also be tied to the save format and the schema, both of
  which change with releases.
- **The assistant edits the working copy in the data folder.** The app holds it open and
  doesn't notice writes from outside: it only counts its own changes. ⌘Z can't undo them,
  and the folder is a hidden one an assistant would have to be given.
- **The assistant for YNAB and Actual too.** That was the first plan: one way in for every
  app. Then YNAB's real Export Plan turned out to have everything but targets, and Actual's
  export has everything. Reading them in the app is exact where an assistant transcribes, keeps
  the person's budget off a company's servers, and works for someone with no assistant. The
  assistant stays for what the app can't read: other apps, screenshots, and YNAB's targets.

## Consequences

- The setup file is a contract between the app and the instructions it ships. A test checks
  the instructions' example against the app's reader, and a change to the format raises its
  `version`.
- Either way, the old app's figures are copied as it shows them: each month's Assigned, Spent
  and Available. The app does the arithmetic. Once the budget start is chosen, the first month
  both the budget and the figures cover gets what each category carried in plus its Assigned.
  Later months get their Assigned.
- The app checks a setup file like anything else from outside: names, amounts and months. A
  file it can't use is refused, with the problems in words the person can paste back to the
  assistant.
- The assistant gets only `Set up with AI`. The prompt the app gives says so, and the
  instructions say it again. The budget and its backups are outside that folder.
- It's offered only while setting up. A budget in use gets it by starting a new budget.
- Payees are never in the setup file. The app reads YNAB's register and Actual's export itself,
  on this computer. When Actual changes its database, the app's reader changes with it.

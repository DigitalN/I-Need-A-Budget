# An AI assistant sets up a budget through a setup file, never the budget itself

Someone moving from YNAB or Actual Budget had to build their categories again by hand, with
every Budgeted amount and the money already in each category. Setting up a new budget now
offers to do it with an AI assistant: one that reads and writes files in a folder you give
it, like Claude. The app makes a folder called `Set up with AI` inside the budget folder and
writes instructions into it (`Instructions for your AI assistant.md`, shipped in the app).
The assistant reads the old app's export or screenshots and writes one **setup file**
there. The app checks the file, then makes the category groups, categories, Budgeted amounts,
notes and Assigned amounts with its own code, as one ⌘Z step, and moves the folder to the
Trash.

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
- **The app reads YNAB's export itself, with no assistant**, as it does Actual's. That would
  be exact, but YNAB's export has no targets, and screenshots need reading. The maintainer
  wanted one way in for every old app, so the app reads itself only what's private: YNAB's
  and Actual's transactions, to learn which payees go where.

## Consequences

- The setup file is a contract between the app and the instructions it ships. A test checks
  the instructions' example against the app's reader, and a change to the format raises its
  `version`.
- The assistant transcribes: it copies each month's Assigned, Spent and Available as the old
  app shows them. The app does the arithmetic. Once the budget start is chosen, the first
  month both the budget and the file cover gets what each category carried in plus its
  Assigned. Later months get their Assigned.
- The app checks the file like anything else from outside: names, amounts and months. A
  file it can't use is refused, with the problems in words the person can paste back to the
  assistant.
- The assistant gets only `Set up with AI`. The prompt the app gives says so, and the
  instructions say it again. The budget and its backups are outside that folder.
- It's offered only while setting up. A budget in use gets it by starting a new budget.
- Payees aren't in the setup file. The app reads YNAB's register and Actual's export itself,
  on this computer.

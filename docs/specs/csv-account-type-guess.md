# A bank's own name never decides the account type in Set up…

Follows #214 and PR 221. All names below are made up or those of real banks and credit unions.

## Problem Statement

When I set up a CSV, the app picks a starting account type from the file's name. If my bank's own
name has a word like "credit", "card" or "savings" in it, that word is read as the type, so the
window starts on the wrong one. I have to notice it and change it, or my chequing account comes in
as a credit card.

PR 221, from a contributor, fixes the most common case: "Credit Union" written with spaces,
underscores, hyphens or as one word. These still start on the wrong type after it:

| File name | Starts on | Should start on |
|---|---|---|
| Sample.Credit.Union.csv | Credit card | Chequing |
| Cardinal Credit Union.csv | Credit card | Chequing |
| Coast Capital Savings chequing.csv | Savings | Chequing |
| Alterna Savings export.csv | Savings | Chequing |
| Sample line of credit.csv | Credit card | Line of credit |

## Solution

The app takes the bank's own name out of the file's name before it looks for a type. What's left
decides: "Coast Capital Savings chequing.csv" starts on Chequing, and "Coast Capital Savings
savings.csv" still starts on Savings. A file named as a line of credit starts on Line of credit.

PR 221 is merged first, as it is, so its author is credited. This work follows in our own pull
request, and one release, 1.6.1, carries both.

## User Stories

1. As someone who banks at a credit union, I want its CSV to start on Chequing when the name says
   nothing else, so that I don't have to correct the type.
2. As someone whose bank puts dots in its file names, I want "Sample.Credit.Union.csv" read like
   "Sample Credit Union.csv", so that punctuation doesn't change the type.
3. As someone who banks at Cardinal Credit Union, I want "Cardinal" not to be read as "card", so
   that my chequing file doesn't start as a credit card.
4. As a Coast Capital Savings customer, I want my chequing file to start on Chequing, so that the
   bank's name isn't mistaken for a savings account.
5. As a Coast Capital Savings customer, I want my savings file to start on Savings, so that taking
   the bank's name out doesn't lose what the rest of the name says.
6. As an Alterna Savings customer, I want the same, so that it works for every bank the app suggests.
7. As someone whose bank's name I typed myself, I want the app to know that name too, so that its
   next new file isn't misread.
8. As someone with a line of credit, I want a file named "line of credit" to start on Line of
   credit, so that it isn't set up as a card.
9. As someone with a line of credit, I want that to hold when the file has a balance column that
   goes up as money goes out, so that the balance doesn't turn it back into a card.
10. As a cardholder, I want "Sample Credit Union Visa.csv" to start on Credit card, so that real
    card names work as before.
11. As a cardholder, I want "Sample credit card.csv" and "CardActivity.csv" to start on Credit card,
    so that ordinary card downloads work as before.
12. As a cardholder whose file has a plain name, I want a balance that goes up as money goes out to
    start it on Credit card, so that #159's rule still protects me.
13. As someone setting up a file of mostly positive amounts, I want "Money out shows as" to go on
    following the type the name suggests, so that my purchases aren't read as deposits.
14. As anyone setting up a file, I want to be able to change the type, so that a wrong guess is
    never more than a starting point.
15. As someone with accounts set up already, I want them left alone, so that an update changes
    nothing I've decided.
16. As the contributor of PR 221, I want my commit merged under my name and my help mentioned in the
    release notes, so that I'm credited.
17. As the maintainer, I want one release for both changes, so that installed copies update once.

## Implementation Decisions

**The guess**

- Only the set-up window's starting type changes, in the page. Nothing changes in how a file is
  read, matched to an account or imported, and the database doesn't change.
- The bank's own name is taken out of the file's name before looking for a type. That covers:
  - every name in the bank list the window already loads: the banks the app suggests and the ones
    already used on accounts. No second list of names is kept in the page;
  - "credit union" after any name, for the many credit unions the app doesn't suggest;
  - "Cardinal", which isn't on the list and contains "card".
- Spaces, dots, underscores, hyphens and nothing at all between words count as the same thing,
  in any capitalization.
- A bank's name you typed yourself counts as the bank's name even if it contains a type word.
- What's left is read in this order, first match wins:
  1. a card brand, looked for in the whole name exactly as today → Credit card;
  2. a line of credit: "line of credit", "credit line", or "LOC" as a word of its own, the words
     the app already reads that way in RBC's CSV → Line of credit;
  3. "card" or "credit" → Credit card;
  4. "saving" → Savings;
  5. anything else → Chequing.
- **The balance:** a balance that goes up as money goes out still makes the type Credit card,
  whatever the name says (#159), with one exception: a file named as a line of credit stays Line of
  credit. Both are debt accounts, so the balance can't tell them apart. The app already accepts such
  a file into a line of credit.
- "Money out shows as" goes on following the type the name suggests, for a card or a line of credit.

**Order of work**

1. Approve GitHub's checks on PR 221. When macOS and Windows both pass, merge it unchanged with a
   merge commit, which keeps the contributor's commit. That closes #214. Post the agreed thank-you.
2. Start our branch from the updated `main`.
3. Our pull request makes the change above and raises `VERSION` to 1.6.1. PR 221 doesn't raise it.
   That's fine this once: nothing is released between the two merges.
4. An independent review, then the merge once both checks pass.
5. Release 1.6.1 by the release checklist. The notes thank resassance by name, without an @.
6. Take #214's line off the list in #173.

The maintainer's go-ahead is needed for the merges, the pull request, the comment and the release.

## Testing Decisions

- A good test sets up a file by name and checks which type the window starts on. It doesn't check
  how the name was taken apart.
- **One seam, and it exists already:** the page test PR 221 adds. It runs the page's own set-up
  window in Node with stand-ins for the app's answers, and reads the selected type. It's extended
  with the real list of suggested banks, so a bank added later is covered too.
- Cases:
  - every row of the table above, and every name PR 221's test has;
  - "Cardinal Credit Union card.csv" and "CardActivity.csv" → Credit card;
  - "Sample Visa line of credit.csv" → Credit card (the brand comes first);
  - "Sample LOC.csv" → Line of credit, and "block.csv" → Chequing;
  - a bank name typed by the person, containing "savings" → Chequing;
  - every suggested bank, with spaces, dots, underscores, hyphens and nothing between words, for
    chequing, savings, a Visa, a credit card and a line of credit;
  - a balance that goes up as money goes out: a plain name and a savings name → Credit card, a line
    of credit's name → Line of credit;
  - "Money out shows as" for a file of mostly positive amounts: Positive for a card's name, Negative
    for "Sample.Credit.Union.csv".
- The new cases must fail on `main` with only PR 221 merged, and pass with the change.
- The whole suite passes on macOS and Windows. The set-up window is also tried with the mouse in the
  preview, with made-up files.
- Prior art: the page tests that run the page's functions in Node, and the set-up CSV tests for the
  balance rule.

## Out of Scope

- Other words in bank names that aren't on the app's list, such as a bank's formal legal name.
- Guessing Credit card from an issuer's name with no card word ("American Express.csv",
  "Capital One.csv").
- Tangerine's and RBC's own files, which don't go through this window.
- Filling in the Bank box from the file's name.
- Changing the type of accounts that are already set up.
- #80's other CSV gaps.

## Further Notes

- The rule was tried in a throwaway script on 1,260 names made from the 42 banks the app suggests,
  in five spellings, for a plain export, chequing, savings, a Visa, a credit card and a line of
  credit: none wrong. With PR 221 alone, 266 are wrong, 210 of them lines of credit.
- PR 221 was checked on a Mac: its new test fails on `main` and passes with its change, and the whole
  suite passes. GitHub's checks haven't run yet, so Windows hasn't been tried.
- No ADR: the guess is easy to change and is only where the window starts.

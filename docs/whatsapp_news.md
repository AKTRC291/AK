# WhatsApp group -> news impact briefs

## Your part (phone, ~20 seconds, once a day in the evening)
1. Google Drive: create a folder **PSX-WhatsApp** (one time).
2. WhatsApp: open the group -> ⋮ -> More -> **Export chat** -> *Include media* if reports are shared as PDFs, else *Without media*.
3. Share sheet -> **Drive** -> folder **PSX-WhatsApp** -> Save.
4. Optional: share an individual research PDF into the same folder for a deeper read.

Nothing is linked to your WhatsApp account; only this one group's export leaves your phone, and only when you export it.

## What runs here (evening scheduled task)
1. Read the newest export in PSX-WhatsApp from Google Drive.
2. `python -m psx_monitor.whatsapp <export> --json` parses it, drops sender names,
   phone numbers and system lines, and keeps only items not seen before.
   Repeats count once: same text (even forwarded, emoji/punctuation changed, or edited),
   same link (tracking parameters ignored), same attached file (WhatsApp prefixes ignored).
3. `data/news/seen.json` keeps only hashes (no message text), for 120 days.
4. Each new item is analysed and a brief is pushed to the Claude app.

## Analysis frame used for each item
- **What it is**: policy / macro data / regulation / company disclosure / broker view / rumour.
- **Credibility**: official source (SBP, PBS, OGRA, PSX notice, company filing) vs broker research vs unverified forward. Rumours are flagged, never treated as fact.
- **Economy channel**: rates, CPI, current account and reserves, PKR, fiscal/tax, energy circular debt, growth.
- **Sector and company impact**: direction (+ / - / neutral), size (EPS or margin effect where it can be estimated), timing (one-off vs recurring).
- **Known traps**: dealer margin is not OMC margin; inventory gains are not recurring EPS; one-off tax items; result date vs board meeting date vs AGM date.
- **Tickers affected** and whether it changes the view on tracked names (MARI, PSO, AIRLINK, LUCK, BOP, APL, SHEL, GO, SYS, and KSE-100 names).

Raw exports are never committed to the repository.

# Changelog

The app shows the newest section's notes when it offers an update. Keep each entry short and in plain words.

## v1.20
- NCLT: a court that's on today's cause list now always says so ("27 matters on today's cause list"), even after its live board has gone blank, instead of looking like nothing is listed.

## v1.19
- Dark mode: a 🌙 Dark / ☀️ Light button in the header. It starts in your Windows setting and remembers your choice.
- Everything fits on one screen: the court cards shrink a little when needed, so there's no scrollbar beside the board.
- NCLT benches are all checked at once when the app opens, so the day's cause lists are ready in about half a minute instead of about three.
- Fixed: NCLAT and NCLT Bengaluru cause lists that share a file name no longer overwrite each other.
- Fixed: a court that had shown a supplementary item (e.g. 08s) no longer stays stuck at that number.
- The loading screen has a plain background.

## v1.18
- NCLT: a court on today's cause list that its bench's live board isn't showing now says "Not on live board · Can't track" with the number of matters listed, and tells you to check in court or on nclt.gov.in (many NCLT boards show nothing). Reminders on such courts carry the same warning.
- All NCLT benches are checked when the app opens and every 5 minutes, and the day's results are kept on disk, so any bench shows its courts at once, even after a restart.

## v1.17
- No more empty "can't reach this page" windows: the app closes its own window when it stops, clears any left over when it starts, and reopens its window after an update.

## v1.16
- Chennai Bench: shown as sitting when its own court list shows matters being finished, even when the main NCLAT board shows nothing; the card shows the last matter finished and when.
- Any NCLAT court: if the main board is blank but the court's own list marks a matter "In Session", that's used as the current item.
- Chennai Court I: item numbers up to the end of the day's PDF cause list are accepted (the board's list fills in during the day).
- Supplementary items (01s, 17s…) no longer count as main-list items, so they can't set off a reminder for item 17.
- A court that isn't sitting now shows "Last item called" instead of "Court is up to".

## v1.15
- A loading screen when the app starts, while it gets the day's boards and cause lists ready.

## v1.14
- Updates: the app checks for a new version every hour, shows what's new, and updates itself in one click.
- NCLT cause lists are read for many more courts: Mumbai I–V, Chandigarh, Hyderabad, Bengaluru, Jaipur, Kolkata I and New Delhi III, plus complete lists for Allahabad and New Delhi II.
- Correct case numbers where the section was read as the case number (Amaravati, New Delhi VI).
- A matter is only counted as heard once it has been before the bench for at least 15 seconds. If the board marks it "completed" without it being called, it's treated as not reached.
- The next hearing date is now looked up for every matter, heard or not.

## v1.13
- Alerts for NCLAT courts and any NCLT bench, from the live display boards and the day's cause lists.
- Find your item by case number; reminders and pop-ups name the matter by its parties.
- "Not reached" follow-up with the next date from case status.
- Fast bench switching, one-screen layout.

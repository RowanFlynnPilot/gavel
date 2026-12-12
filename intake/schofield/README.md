# City of Schofield: saved agendas and minutes

The city's website stops automated readers, so the tracker cannot fetch its
documents. A person saves them here instead, and the tracker summarizes
whatever is in this folder on its next run.

## How to add a meeting

1. Download the agenda (or the minutes) from the city's site, or save the
   file the clerk sent.
2. Name it for the meeting and put it in this folder:

   ```
   2026-12-15 City Council agenda.pdf
   2026-12-15 City Council minutes.pdf
   2026-12-15 6pm City Council agenda.pdf
   ```

   - The date of the meeting, as year-month-day.
   - The start time, if you know it ("6pm", "6.30pm"). Optional. Use a
     period, not a colon: a file name cannot hold a colon.
   - The meeting's name as the city gives it.
   - The word `agenda` or `minutes`.
   - `.pdf`, `.docx` or `.txt`.

3. Save an agenda before the meeting and it shows under Upcoming with a
   preview. After the meeting it becomes a card written from the agenda.
   Save the minutes later, under the same date and name, and the card is
   rewritten from what happened.

The scheduled task on the newsroom's machine sends new files up by itself.
From another computer, upload the file to this folder on GitHub.

## Things to know

- **Use the same name for the agenda and the minutes.** "City Council" and
  "Common Council" would be read as two meetings.
- **A scanned PDF** (a picture of the page) is read by software, which can
  misread a number or a name. The summary tells readers so. If you have the
  time, typing or pasting the text into a `.txt` file with the same name
  gives a more reliable summary.
- **A file whose name doesn't fit the pattern stops the run with an error**
  that names the file, so a typo is noticed instead of a meeting going
  missing.
- These files are public, like the rest of this repository. Save only what
  the city itself published.

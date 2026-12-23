# Imports

Campus staff can bring clubs, people, memberships, officers, past events and attendance from another system into Engage, with CSV or XLSX files. [Import files](../import/README.md) has the columns, the templates and how to find sign-in IDs.

It is in the top bar, under **Manage > Import data**. The list has every import, and **Upload a file** starts a new one.

## How an import goes

1. **Upload** one file. Say what it holds, which system it comes from (Engage never chooses one for you) and, for a file of people, which sign-in they use. The sign-in must be turned on, and an LTI registration must be approved first. For memberships, events and attendance the page says in which time zone the days and times are read, and names the campus time zone (`ENGAGE_TIME_ZONE`). Check it before you import.
2. **Choose the columns.** Engage suggests a field for each column whose name it knows, and remembers your choice for the next file from the same system.
3. **Review the rows.** Engage checks every row and says what it will do. Nothing is written yet. A row with an **error** is left out. A row that creates or updates something can have a **remark**. It is imported, so read the remark first: it says, for example, that the row creates a second account for someone. A **skipped** row changes nothing, because Engage keeps what it has, and says why. The list opens on the errors, then on the remarks, on people who have an account already, or on the skipped rows. The errors and remarks can be downloaded as a CSV file.

   Look at the names, not only at the numbers. Each row shows the names that Engage has for its IDs. When they are not the ones you expect, the file has the wrong system or an ID column is the wrong one. An update shows the name of the club or event in Engage now. Open a row to see what each value became, from which column, and what changes.
4. **Apply.** Engage first asks you to compare the system, the file and the numbers. If a colleague had the rows checked again in the meantime, nothing starts, and you see the new numbers first. Rows without an error are imported in the background. If the import stops because of a technical problem, apply it again, and it goes on where it stopped. After an import has written rows, its columns cannot change. Import the rest, or upload the file again.

Finish an import within 7 days of the upload, or sooner when `ENGAGE_IMPORT_RETENTION_DAYS` is lower. After that Engage deletes the file and cancels the import.

You can cancel an import before you apply it, and also after it failed. Cancelling undoes nothing: the rows that were imported before it failed stay, and Engage says how many there are. There is no undo.

### What each state means

The page of an import updates by itself. You can leave it and come back.

| State | What it means | What you can do |
| --- | --- | --- |
| Reading the file | Engage reads the columns in the background. | Wait. If nothing changes for several minutes, look under **Manage > Setup health** whether the background worker runs. |
| Waiting for the columns | The file was read. | Choose the columns, then **Check the rows**. |
| Checking the rows | Engage works out what each row does. | Wait. |
| Ready to import | Nothing is imported yet. | Review the rows, then **Apply import**, **Change the columns** or cancel. |
| Importing | The rows are being written. Engage imports one file at a time, so this one can wait for an earlier one. | Wait. It cannot be cancelled now. |
| Imported | It is done. | Approve the officers, and upload the next file. |
| Imported with errors | It is done, but the rows with an error were left out. | Correct them in your file and upload it again. |
| Nothing imported | Errors left nothing to write. | Correct your file and upload it again. |
| File not read | The file has a problem, or Engage had one. Nothing was imported. | Upload a corrected file, or **Try again**. |
| Rows not checked | The check stopped. Nothing was imported, and your columns are kept. | **Check the rows** again, within 7 days of the upload. |
| Stopped while importing | Some rows can be imported already. They stay. | **Import the rest**, or cancel. The list opens on the rows that are not imported. |
| Cancelled | Someone cancelled it, or it waited so long that Engage did. Rows that were imported before stay. | Upload the file again. |

Engage deletes the rows of old imports. Their page then has only the counts, and one that stopped while importing cannot go on. Upload the file again.

## What people see

- **Imported people have an account at once.** Once the memberships are imported too, they are in the member lists of their clubs, before they ever sign in. Managers of a club see who has not signed in yet.
- **They get nothing until they sign in.** No notice, email or push goes to them. An import sends nothing to anyone else either, and it sends no webhook and no grade.
- **At the first sign-in** they find their clubs and history. Their name and email address then come from the sign-in and replace the name from the file.
- **On the involvement record,** imported clubs and events are listed apart, as "Imported from" and the name of the other system. They are not shown as check-ins that Engage verified. Someone who left an imported club and joins it again in Engage is a member like any other from that day.
- **On the event page and in My activity,** the event says "Imported" next to its date, and the person's attendance says "Attendance imported" and not "Checked in".

## Officers

A file never makes anyone an officer. A person with the role officer joins as a member, and the seat waits until campus staff approve or decline it. The seats of all imports are on one page: choose **Review** on the list of imports. The same list is on the page of each imported memberships file. Approving gives the person the rights of an officer, also when they have not signed in yet. A seat whose term has ended is skipped, with the reason. Nobody gets a message about it.

## Where imported history does not count

- **Reports** leave out imported events, attendance and memberships from the figures about activity. Imported members do count as active members. A club's report says how many imported events and attendance records it has.
- **Badges:** imported attendance earns none, and an imported membership or officer seat counts only for terms that start after the import. `ENGAGE_IMPORT_COUNTS_FOR_BADGES` changes both.
- **Feedback:** nobody can rate an imported event.
- **Course spaces:** an import never puts anyone in one.

So an imported event stays in the past. An officer can correct its times, but cannot move it to the future. Create a new event instead.

## What an import never changes

- **An account that somebody uses.** An imported file changes no name, address or role of it. It can only add memberships and attendance.
- **A name.** A later file never changes a person's name, not even before the first sign-in.
- **A decision made in Engage.** Someone who was removed from a club, or left it, stays out. A field of a club or event that someone edited in Engage keeps the edited value. The start, end and time zone of an event count as one field.

## Unused accounts

An account that nobody has signed in to is erased 400 days after the last file that had the person. `ENGAGE_IMPORT_UNCLAIMED_DAYS` changes this. When a club loses an officer this way, the server log names the club. An account that staff closed is kept, so that it stays closed.

[Privacy](../privacy.md#83-imports) says what is stored, for how long, and what happens when someone asks to be erased.

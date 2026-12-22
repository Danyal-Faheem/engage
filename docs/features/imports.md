# Imports

Campus staff can bring clubs, people, memberships, officers, past events and attendance from another system into Engage, with CSV or XLSX files. [Import files](../import/README.md) has the columns, the templates and how to find sign-in IDs.

## How an import goes

1. **Upload** one file. Say what it holds, which system it comes from and, for a file of people, which sign-in they use. The sign-in must be turned on, and an LTI registration must be approved first.
2. **Choose the columns.** Engage suggests a field for each column whose name it knows, and remembers your choice for the next file from the same system.
3. **Review the rows.** Engage checks every row and says what it will do. Nothing is written yet. The problems can be downloaded as a CSV file.
4. **Apply.** Rows without an error are imported in the background. If the import stops because of a technical problem, apply it again, and it goes on where it stopped.

You can cancel an import before you apply it, and also after it failed. Cancelling undoes nothing: the rows that were imported before it failed stay, and Engage says how many there are. There is no undo.

## What people see

- **Imported people have an account at once.** They are in the member lists of their clubs before they ever sign in. Managers of a club see who has not signed in yet.
- **They get nothing until they sign in.** No notice, email or push goes to them. An import sends nothing to anyone else either, and it sends no webhook and no grade.
- **At the first sign-in** they find their clubs and history. Their name and email address then come from the sign-in and replace the name from the file.
- **On the involvement record,** imported clubs and events are listed apart, as "Imported from" and the name of the other system. They are not shown as check-ins that Engage verified. Someone who left an imported club and joins it again in Engage is a member like any other from that day.

## Officers

A file never makes anyone an officer. A person with the role officer joins as a member, and the seat waits until campus staff approve or decline it. Approving gives the person the rights of an officer, also when they have not signed in yet. A seat whose term has ended is skipped, with the reason. Nobody gets a message about it.

## Where imported history does not count

- **Reports** leave out imported events, attendance and memberships from the figures about activity. Imported members do count as active members. A club's report says how many imported events and check-ins it has.
- **Badges:** imported check-ins earn none, and an imported membership or officer seat counts only for terms that start after the import. `ENGAGE_IMPORT_COUNTS_FOR_BADGES` changes both.
- **Feedback:** nobody can rate an imported event.
- **Course spaces:** an import never puts anyone in one.

So an imported event stays in the past. An officer can correct its times, but cannot move it to the future. Create a new event instead.

## What an import never changes

- **An account that somebody uses.** An imported file changes no name, address or role of it. It can only add memberships and attendance.
- **A name.** A later file never changes a person's name, not even before the first sign-in.
- **A decision made in Engage.** Someone who was removed from a club, or left it, stays out. A field of a club or event that someone edited in Engage keeps the edited value.

## Unused accounts

An account that nobody has signed in to is erased 400 days after the last file that had the person. `ENGAGE_IMPORT_UNCLAIMED_DAYS` changes this. When a club loses an officer this way, the server log names the club. An account that staff closed is kept, so that it stays closed.

[Privacy](../privacy.md#83-imports) says what is stored, for how long, and what happens when someone asks to be erased.

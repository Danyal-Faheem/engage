# Import files

Each file holds one kind of record. Start from a template: it has the column names and a few invented rows. Delete those rows before you upload it. Upload the file under **Manage > Import data**, where you can also download a template without rows. [Imports](../features/imports.md) explains the steps.

| Order | File | Template |
| --- | --- | --- |
| 1 | Clubs | [clubs.csv](templates/clubs.csv) |
| 2 | People | [people.csv](templates/people.csv) |
| 3 | Memberships and officers | [memberships.csv](templates/memberships.csv) |
| 4 | Past events | [events.csv](templates/events.csv) |
| 5 | Attendance | [attendance.csv](templates/attendance.csv) |

Import them in this order. Memberships need the clubs and people, events need the clubs, and attendance needs the events and people. You can leave out the kinds you do not have.

## Before you start

- **Set the campus time zone** (`ENGAGE_TIME_ZONE`) and check it before the first import. Event times without a time zone or an offset are read in it, and so are the check-in times of those events. A later file cannot correct a wrong check-in time.
- **Tell the people in the files.** They are in the member lists of their clubs as soon as you apply the memberships.
- **Take out people who asked to be erased,** from every file. Engage refuses people it erased itself from v0.4.0 on, but only when the file names them by the same sign-in.
- **Add the terms and officer positions** that the memberships file names. Terms are in Django admin, under **Organizations > Terms**, and positions are on the club page.
- **Find the sign-in IDs.** This takes the longest. See [below](#sign-in-ids).

## The files

- **Format:** CSV in UTF-8, or XLSX. In a workbook, Engage reads the first visible sheet. The first row has the column names.
- **Size:** at most 5 MB and 20,000 rows (`ENGAGE_IMPORT_MAX_ROWS`). Split a longer file. A workbook can hold about 500,000 filled cells in all its sheets, so 20,000 rows fit with up to about 20 columns. A CSV has no such limit.
- **IDs must be text.** Format the ID columns as text in the spreadsheet before you type or paste. A number cell loses its leading zeros and rounds long numbers, so Engage refuses it, and an ID such as `1.23457E+11` too. **In a CSV, Engage cannot see that leading zeros are missing.** Check a few IDs in a text editor before you upload it.
- **Dates** up to 1900-01-01 are refused, because some systems write such a date when they have none.
- **An empty cell says nothing.** A new record gets the default, and an existing one keeps its value.
- **Formulas:** Engage reads the last result that the spreadsheet saved, and refuses a workbook with a formula that has none. When another program made a file with formulas, open it in a spreadsheet and save it first.
- **Merged cells** are refused. Unmerge them and fill in each cell.
- **Hidden rows and columns** are read like all others, also rows that a filter hides. Delete the ones you do not want.
- **The short name of the other system** ties the files together. Use the same one for all files from that system. Its IDs only have to be unique within it.

### Times when the clocks change

In autumn an hour happens twice. A time in it without an offset is read as the first of the two. In spring an hour is left out, and a time in it moves an hour ahead. Write the offset when that matters, such as `2024-11-03T01:30:00-05:00`.

### Clubs

| Column | Needed | Value |
| --- | --- | --- |
| `source_id` | Yes | The club's ID in the other system. |
| `name` | Yes | Must not be in use by another club or application. |
| `slug` | | The end of the web address, such as `chess-club`. Made from the name when empty. |
| `category` | | `academic`, `engineering_tech`, `arts_media`, `sports_wellness` or `social_community` |
| `description` | | Text. |
| `membership_policy` | | `open`, `approval` or `closed` |
| `visibility` | | `listed` or `unlisted` |
| `status` | | `active` or `inactive` |
| `contact_email` | | Shown to everyone who can open the club. Use a shared address. |
| `website_url` | | A full address that starts with `https://`. |

A club that is in Engage already, but was not imported, is not matched by its name. Its row is an error.

### People

| Column | Needed | Value |
| --- | --- | --- |
| `source_id` | Yes | The person's ID in the other system. |
| `subject` | Yes | The [sign-in ID](#sign-in-ids). |
| `display_name` | Yes | Shown until the first sign-in. |
| `email_hint` | | Shown only while you review the rows. Engage warns when someone with this address has an account already. It never matches a person by it. |

### Memberships and officers

| Column | Needed | Value |
| --- | --- | --- |
| `club_source_id` | Yes | `source_id` of the club. |
| `person_source_id` | Yes | `source_id` of the person. |
| `role` | | `member` or `officer` |
| `officer_title` | | For an officer without a position in Engage, such as `President`. |
| `position` | | The title of a position that the club has in Engage. Use this or `officer_title`. |
| `term` | | The name of a term in Engage. |
| `joined_on` | | `2024-09-01`. The day of the import when empty. |
| `left_on` | | For someone who left. They are not in the member list. Needs `joined_on`, because the involvement record shows when they joined. |

An officer seat waits for approval by campus staff. Someone who left gets no seat. A later file with another title, position or term does not change the seat: its row is skipped, and you change the seat in Engage.

### Past events

| Column | Needed | Value |
| --- | --- | --- |
| `source_id` | Yes | The event's ID in the other system. |
| `club_source_id` | Yes | `source_id` of the club. |
| `title` | Yes | Text. |
| `starts_at`, `ends_at` | Yes | `2024-09-01 18:00`, or with an offset: `2024-09-01T18:00:00-04:00`. A date without a time is refused, but a date cell of a workbook is read as midnight. Engage adds a remark to a start or a check-in at midnight that has no offset, because the real time may be missing. An end gets none. |
| `timezone` | | Such as `America/New_York`. The campus time zone when empty, also when the event was imported with another one before. |
| `location`, `description` | | Text. |
| `category` | | `workshop`, `social`, `speaker`, `competition` or `meeting` |

The event must have ended. Create events that are still to come in Engage, so that people can sign up.

### Attendance

| Column | Needed | Value |
| --- | --- | --- |
| `event_source_id` | Yes | `source_id` of the event. |
| `person_source_id` | Yes | `source_id` of the person. |
| `checked_in_at` | | When the person arrived, written like the times of an event and in its time zone unless it has an offset. The start of the event when empty. Engage adds a remark when it is more than a day before or after the event. |

One row is one person who was there. Leave out people who signed up and did not come.

## Sign-in IDs

The sign-in ID (`subject`) is what the sign-in sends to Engage for a person. **Whoever signs in with that ID gets the account,** with its clubs and officer seats. A wrong ID gives them to someone else, or to nobody. An email address or a username is not a sign-in ID. Some sign-ins send a name such as `eduPersonPrincipalName` or a UPN, which looks like an address. Use it only if your campus never gives it to another person later.

| Sign-in | The ID | Where to find it |
| --- | --- | --- |
| Open edX | The numeric user ID | The address of the user's page in the LMS admin, or the `auth_user` table of the LMS. |
| Moodle | The numeric user ID | `id` in the user table. A user's profile page has it in its address. |
| Canvas | The numeric user ID | The address of the user's page in Canvas, which ends in `/users/` and the ID. |
| OpenID Connect | The `sub` claim | Your identity provider. See the next paragraph. |
| SAML | The NameID, or the attribute that the provider in Engage names as its identifier | Your identity provider. |
| LTI launch | The `sub` that the LMS sends in a launch | The LMS. Some send an ID that no report shows. |

**Some identity providers send a different `sub` to every application.** [Microsoft Entra ID does](https://learn.microsoft.com/en-us/entra/identity-platform/id-token-claims-reference), so the object ID from its user list is not the `sub`. With SAML you can choose which attribute identifies a person, so you can pick one that your directory can export and that never changes.

**A SAML provider that identifies people by email address cannot be used.** A campus can give a former student's address to someone new, who would then get the account. Choose a permanent NameID or an attribute first.

If people sign in through the login provider and also open Engage from the LMS, import them with the login provider. Their accounts are joined when they come from the LMS.

### Check the IDs with one person first

1. Ask a colleague who has signed in to Engage, and find their row in your file.
2. Upload a file with only that row, choose **Check the rows**, and look at the review. Do not apply it.
3. **No change** without another person's name means that the ID is right: Engage found their account. When the row says **This sign-in ID belongs to** someone else, or **Create**, the ID is wrong.
4. Choose **Cancel import**.

## What a row does

| Result | Meaning |
| --- | --- |
| Create | A new record. |
| Update | A club or event gets new values from the file. |
| No change | Engage has this already. |
| Skip | Engage has something else, and keeps it. The remark says what. For example, somebody changed the club or event in Engage, or it changed after you checked this file. |
| Error | The row is left out. The other rows are imported. |

**Download errors and remarks** on the page of the import gives you every error and remark with its row number. The name of the button says which of the two there are. Correct the rows with an error in your file and upload it again. The rows that were imported before then change nothing.

**In a file of people, compare the names of the rows with No change** before you import it. A sign-in ID of the wrong column can belong to somebody else, and a later file cannot correct it.

## Import a file again

- **After you correct the campus time zone** (`ENGAGE_TIME_ZONE`), import the file of events again. The events move, and so do the check-ins that had no time in the file. **A check-in time that was read in the wrong time zone stays wrong**, also when you import the attendance again, because Engage keeps the check-in it has. An import that was checked before the correction still has the old time zone, so check it again before you import it.
- **Clubs and events** change only where the file has a new value and nobody edited the field in Engage since the last import. The start, end and time zone of an event count as one field. A club or event that was deleted in Engage does not come back.
- **People:** a later file never changes a person's name or sign-in ID. A person whose sign-in ID changed is an error.
- **Memberships and attendance** are only ever added. An existing membership stays as it is, whatever its state.
- **A row that is no longer in the file** changes nothing. An import deletes nothing.

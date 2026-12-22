# Clubs and officers

## Officer positions

A position is a seat in a club, such as President. Staff add, rename and delete positions on the club page, under **Members**, and can mark one position as the primary contact. Each position keeps handover notes, which staff and the officer who holds it can edit.

Only the club's officers and campus staff can open the list of positions, with its handover notes and seat holders. The names and titles of a club's officers are not private: the club page lists them for everyone who can see it.

More than one officer can hold a position, for example during a handover. Appointing someone to a position that is already held does not end the other seat.

## Appoint an officer

1. Open the club page and choose **Members**.
2. Choose **Appoint** beside a vacant position, or **Make officer** beside a member's name.
3. Choose the member and the position. **Other title** gives a title without a position.
4. Change the term or the last day if you need to. The sheet starts with the current term, and the seat ends with the term unless you set another last day. The sheet tells you when that term ends within 14 days.
5. Choose **Appoint**. The person gets a notice.

Only active members can be appointed. Appointing someone who is already an officer moves them to the new seat and keeps the old one in their history.

## End a seat

Choose **End seat** beside the officer's name. The person loses officer access at once. They stay a member, and the seat stays in their history. Officers who hold no position are listed below the positions, so their seats can be ended there too.

The worker ends a seat by itself once its last day has passed.

## Who may appoint

`ENGAGE_OFFICER_APPOINTMENTS` decides who may appoint officers and end their seats:

| Value | Who |
| --- | --- |
| `staff` (default) | Campus staff only. |
| `primary_contact` | Campus staff, and in each club the officer who holds the primary contact position. |

With `primary_contact`, some changes still need campus staff:

- The primary contact cannot change, extend or end their own seat. They can still leave the club, which gives up the seat and only reduces their own access.
- Only staff can appoint someone to the primary contact position, or end the seat of someone who holds it.
- Only staff can add, rename or delete positions, or choose which one is the primary contact.
- Only staff can appoint someone under a term that has ended.
- A primary contact whose seat has passed its last day can no longer appoint anyone, even before the worker ends the seat.
- While nobody holds the primary contact position, only staff can appoint. The club page says so.
- In course spaces, only staff can appoint. Archived clubs take no new officers.

The audit log records who appointed each officer and who ended each seat.

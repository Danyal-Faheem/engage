/**
 * Helpers that read a person out of the two member payload shapes the API returns.
 */

import type { PublicMember } from "../../types";

/**
 * Safely extracts the display name from a member record, supporting both
 * MembershipSerializer (returned to officers/staff) and PublicMemberSerializer (returned to learners).
 * An account without a name shows its email address, which only officers and staff receive.
 *
 * @param member - Member object containing display_name or user.display_name.
 * @returns Non-empty display name string.
 */
export function getMemberName(member: unknown): string {
  if (!member || typeof member !== "object") return "Member";
  const m = member as {
    user?: { display_name?: string; email?: string | null };
    display_name?: string;
  };
  return m.user?.display_name || m.display_name || m.user?.email || "Member";
}

/**
 * Safely extracts the user identifier from a member record.
 *
 * @param member - Member or membership object.
 * @returns UUID string or undefined.
 */
export function getMemberUserId(member: PublicMember): string | undefined {
  return member.user_id || member.user?.id;
}

/**
 * Picks a day for a new event: a Tuesday eight to nine weeks away. The event stays upcoming for the
 * whole run, and text that names the weekday does not depend on the day the test runs.
 *
 * @returns The day as `YYYY-MM-DD`, ready to join with a time for a date and time field.
 */
export function upcomingTuesday(): string {
  const day = new Date();
  // UTC throughout, because toISOString() below is UTC. Sunday is 0, so Tuesday is 2.
  day.setUTCDate(day.getUTCDate() + 8 * 7);
  day.setUTCDate(day.getUTCDate() + ((2 - day.getUTCDay() + 7) % 7));
  return day.toISOString().slice(0, 10);
}

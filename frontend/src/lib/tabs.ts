/**
 * Keyboard model for the ARIA tablist pattern (roving tabindex, automatic activation).
 *
 * @param key - `KeyboardEvent.key` pressed on the focused tab.
 * @param current - Index of the focused tab.
 * @param count - Number of tabs.
 * @returns The index to focus and activate, or null when the key is not a tab key.
 */
export function nextTabIndex(key: string, current: number, count: number): number | null {
  if (count <= 0) return null;
  switch (key) {
    case "ArrowRight":
      return (current + 1) % count;
    case "ArrowLeft":
      return (current - 1 + count) % count;
    case "Home":
      return 0;
    case "End":
      return count - 1;
    default:
      return null;
  }
}

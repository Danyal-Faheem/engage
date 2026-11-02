import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

/**
 * Merges Tailwind and conditional class names safely without style collisions.
 *
 * @param inputs - Array of class values, objects, or conditionals.
 * @returns Combined and deduplicated className string.
 */
export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

/**
 * Picks the singular or plural noun for a count using English plural rules, so that only
 * exactly one reads as singular ("1 member", "0 members", "2 members").
 *
 * @param count - Number the noun describes.
 * @param singular - Noun form used for exactly one.
 * @param plural - Noun form for every other count; defaults to the singular with an "s".
 * @returns The noun form that matches the count.
 */
export function pluralize(count: number, singular: string, plural = `${singular}s`): string {
  return new Intl.PluralRules("en-US").select(count) === "one" ? singular : plural;
}

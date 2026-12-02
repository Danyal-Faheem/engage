/**
 * The "Poster" link on an event page, for the people who run the event. It opens the printable
 * poster, so an officer can put it up on a noticeboard.
 */

import { Printer } from "lucide-react";
import type React from "react";
import { Link } from "react-router-dom";
import { buttonClasses } from "../common/Button";

/** Props for {@link EventPosterLink}. */
export interface EventPosterLinkProps {
  /** The event whose poster opens. */
  eventId: string;
}

/**
 * A tertiary link to the event's printable poster. It sits in the share row beside "Copy link".
 * The poster always opens at the top-level event route, because its QR code points there too.
 *
 * @param props - The event whose poster to open.
 * @returns The link, styled as a tertiary button.
 */
export const EventPosterLink: React.FC<EventPosterLinkProps> = ({ eventId }) => (
  <Link to={`/events/${eventId}/poster`} className={buttonClasses("tertiary")}>
    <Printer className="size-4" aria-hidden="true" />
    <span>Poster</span>
  </Link>
);

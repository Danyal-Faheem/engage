/**
 * Staff page at /manage/setup: what needs attention, the first-run checklist, a check of the
 * connections to the LMS, and the checks that passed. The server runs the same checks for the
 * `engage_doctor` command. Compact density, because this is an office screen.
 */

import {
  Circle,
  CircleAlert,
  CircleCheck,
  CircleHelp,
  ExternalLink,
  Info,
  TriangleAlert,
} from "lucide-react";
import type React from "react";
import { useId, useState } from "react";
import { useAuth } from "../../hooks/useAuth";
import {
  useAcknowledgeSetupItem,
  useRunNetworkChecks,
  useSendTestEmail,
  useSetupHealth,
} from "../../hooks/useSetupHealth";
import { requestErrorMessage } from "../../lib/api";
import {
  checklistIsComplete,
  connectionState,
  findingKey,
  setupFindings,
} from "../../lib/setupHealth";
import { cn } from "../../lib/utils";
import type { SetupCheck, SetupChecklistItem, SetupHealth } from "../../types";
import { Alert } from "../common/Alert";
import { Button } from "../common/Button";
import { controlClassName, FormField } from "../common/FormField";
import { Modal } from "../common/Modal";
import { Skeleton } from "../common/Skeleton";

/** Longest note the server stores. */
const NOTE_MAX = 300;

/** How a status looks: its words, an icon and a text colour. */
interface StatusLook {
  label: string;
  Icon: typeof Info;
  className: string;
}

const LEVELS: Record<SetupCheck["level"], StatusLook> = {
  fail: { label: "Problem", Icon: CircleAlert, className: "text-danger-text" },
  warn: { label: "Warning", Icon: TriangleAlert, className: "text-warning-text" },
  info: { label: "Note", Icon: Info, className: "text-info-text" },
  ok: { label: "OK", Icon: CircleCheck, className: "text-success-text" },
};

const ITEM_STATES: Record<SetupChecklistItem["state"], StatusLook> = {
  done: { label: "Done", Icon: CircleCheck, className: "text-success-text" },
  todo: { label: "To do", Icon: Circle, className: "text-muted" },
  unknown: { label: "Could not check", Icon: CircleHelp, className: "text-warning-text" },
};

/** A finished item that Engage found out itself. */
const SET_UP: StatusLook = { ...ITEM_STATES.done, label: "Set up" };

/** Props for {@link StatusRow}. */
interface StatusRowProps {
  /** What the row is about. */
  title: string;
  /** The status, in words as well as an icon. */
  look: StatusLook;
  /** One or two sentences. */
  children?: React.ReactNode;
  /** Links and buttons. They wrap under the text on a phone. */
  actions?: React.ReactNode;
}

/**
 * One line of a list: a title with its status, a message and the actions.
 *
 * @param props - The content of the row.
 * @returns A list item.
 */
const StatusRow: React.FC<StatusRowProps> = ({ title, look, children, actions }) => (
  <li className="flex min-h-(--row-height) flex-col justify-center gap-x-4 gap-y-1 border-b border-border py-3 sm:flex-row sm:items-center sm:justify-between">
    <div className="min-w-0 flex-1">
      <p className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
        <span className="text-subheading text-text">{title}</span>
        <span className={cn("inline-flex items-center gap-1 text-small", look.className)}>
          <look.Icon className="size-4 shrink-0" aria-hidden="true" />
          {look.label}
        </span>
      </p>
      {children && <p className="break-words text-body text-text">{children}</p>}
    </div>
    {actions && (
      <div className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-2">{actions}</div>
    )}
  </li>
);

/**
 * Link to the section of the docs about one row. It opens a new tab, so the page stays open.
 *
 * @param props - The address, the link text and what the link is about.
 * @returns The link.
 */
const DocLink: React.FC<{ href: string; label: string; about: string }> = ({
  href,
  label,
  about,
}) => (
  <a
    href={href}
    target="_blank"
    rel="noopener noreferrer"
    aria-label={`${label}: ${about} (opens in a new tab)`}
    className="inline-flex min-h-11 items-center gap-1.5 text-body text-link hover:underline"
  >
    {label}
    <ExternalLink className="size-4" aria-hidden="true" />
  </a>
);

/**
 * Writes a server time in the reader's own time zone.
 *
 * @param iso - ISO 8601 time.
 * @returns For example "5 Oct 2026, 10:30".
 */
function formatTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

/**
 * The setup page.
 *
 * @returns The page, a skeleton while it loads, or advice for when it cannot load.
 */
export const SetupHealthPage: React.FC = () => {
  const health = useSetupHealth();

  return (
    <div data-density="compact" className="mx-auto w-full max-w-[960px] space-y-8 py-6">
      <header className="space-y-1">
        <h1 className="text-title text-text">Setup health</h1>
        <p className="text-body text-muted">
          What Engage finds when it checks this install, and what is left to set up.
        </p>
      </header>

      {health.isPending && (
        <div role="status" aria-busy="true">
          <span className="sr-only">Checking the install</span>
          <Skeleton className="h-64 w-full" />
        </div>
      )}
      {health.isError && (
        <Alert
          variant="danger"
          title="Setup health could not load"
          action={
            <Button variant="outline" size="sm" onClick={() => health.refetch()}>
              Retry
            </Button>
          }
        >
          If this keeps happening, run <code>engage_doctor</code> on the server. It also works when
          the database is down.
        </Alert>
      )}
      {health.data && <SetupSections health={health.data} />}
    </div>
  );
};

/**
 * The page's sections. What needs attention is first, because the banner on the home page leads
 * here. The checklist follows until it is complete, then it is at the end.
 *
 * @param props - The page's data.
 * @returns The sections.
 */
const SetupSections: React.FC<{ health: SetupHealth }> = ({ health }) => {
  const { attention, fine } = setupFindings(health);
  const complete = checklistIsComplete(health.checklist);
  const checklist = <ChecklistSection items={health.checklist} />;
  const connectionsTested =
    connectionState(health) === "finished" || !!health.latest_network_run?.results.length;

  return (
    <>
      <section aria-labelledby="attention-heading" className="space-y-3">
        <h2 id="attention-heading" className="text-heading text-text">
          Needs attention
        </h2>
        {attention.length > 0 ? (
          <>
            <p className="max-w-prose text-body text-muted">
              Some of these can only be fixed on the server. Send them to the person who runs it.
            </p>
            <ul className="border-t border-border">
              {attention.map((finding) => (
                <StatusRow
                  key={findingKey(finding)}
                  title={finding.title}
                  look={LEVELS[finding.level]}
                  actions={
                    <DocLink href={finding.doc_url} label="How to fix" about={finding.title} />
                  }
                >
                  {finding.message}
                </StatusRow>
              ))}
            </ul>
          </>
        ) : (
          <p className="text-body text-muted">
            {connectionsTested
              ? "Engage found no problems."
              : "Engage found no problems in its own settings. The connections to your LMS are not tested yet."}
          </p>
        )}
      </section>

      {!complete && checklist}

      <ConnectionsSection health={health} />

      <section aria-labelledby="fine-heading" className="space-y-3">
        <h2 id="fine-heading" className="text-heading text-text">
          Passed checks and notes
        </h2>
        <ul className="border-t border-border">
          {fine.map((finding) => (
            <StatusRow key={findingKey(finding)} title={finding.title} look={LEVELS[finding.level]}>
              {finding.message}
            </StatusRow>
          ))}
        </ul>
      </section>

      {complete && checklist}
    </>
  );
};

/**
 * Starts a check of the connections to the LMS and says where the last one stands. Its findings
 * are in the lists above and below.
 *
 * @param props - The page's data.
 * @returns The section.
 */
const ConnectionsSection: React.FC<{ health: SetupHealth }> = ({ health }) => {
  const check = useRunNetworkChecks();
  const state = connectionState(health);
  const run = health.latest_network_run;

  return (
    <section aria-labelledby="connections-heading" className="space-y-3">
      <h2 id="connections-heading" className="text-heading text-text">
        Connections to your LMS
      </h2>
      <p className="max-w-prose text-body text-muted">
        Test whether Engage can reach your LMS and sign in to it. The results join the lists on this
        page. One test can run every 5 minutes.
      </p>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Button
          variant="outline"
          isLoading={check.isPending || state === "checking"}
          onClick={() => check.mutate()}
        >
          Check connections
        </Button>
        <p role="status" className="text-body text-text">
          {state === "never" && "Not checked yet."}
          {state === "checking" && "Checking. This can take a minute."}
          {state === "finished" && run?.finished_at && (
            <>
              Last checked {formatTime(run.finished_at)}.
              {run.results.length === 0 && " There is no connection to check yet."}
            </>
          )}
        </p>
      </div>
      {state === "stuck" && (
        <Alert variant="warning" title="The check has not finished">
          The background worker may not be running. Start it, then check the connections again.
        </Alert>
      )}
      {check.isError && (
        <Alert variant="danger" title="The check did not start">
          {requestErrorMessage(check.error)}
        </Alert>
      )}
    </section>
  );
};

/**
 * The first-run checklist. Engage works out most items itself. Staff mark the others.
 *
 * @param props - The items.
 * @returns The section, with the dialog that marks an item as done.
 */
const ChecklistSection: React.FC<{ items: SetupChecklistItem[] }> = ({ items }) => {
  const change = useAcknowledgeSetupItem();
  const [marking, setMarking] = useState<SetupChecklistItem | null>(null);
  const done = items.filter((item) => item.state === "done").length;
  // Open items first. The order is otherwise that of the server.
  const ordered = [
    ...items.filter((item) => item.state !== "done"),
    ...items.filter((item) => item.state === "done"),
  ];

  return (
    <section aria-labelledby="checklist-heading" className="space-y-3">
      <div>
        <h2 id="checklist-heading" className="text-heading text-text">
          First-run checklist
        </h2>
        <p className="text-body text-muted">
          {done} of {items.length} done
        </p>
      </div>
      {change.isError && !marking && (
        <Alert variant="danger">{requestErrorMessage(change.error)}</Alert>
      )}
      <ul className="border-t border-border">
        {ordered.map((item) => (
          <ChecklistRow
            key={item.key}
            item={item}
            isBusy={change.isPending && change.variables?.key === item.key}
            onMark={() => {
              change.reset();
              setMarking(item);
            }}
            onUndo={() => change.mutate({ key: item.key, note: null })}
          />
        ))}
      </ul>
      <Modal
        isOpen={marking !== null}
        onClose={() => setMarking(null)}
        title="Mark as done"
        subtitle={marking?.title}
        maxWidth="sm"
      >
        {marking && (
          <MarkDoneForm
            error={change.error}
            isSaving={change.isPending}
            onCancel={() => setMarking(null)}
            onSave={(note) =>
              change.mutate({ key: marking.key, note }, { onSuccess: () => setMarking(null) })
            }
          />
        )}
      </Modal>
    </section>
  );
};

/** Props for {@link ChecklistRow}. */
interface ChecklistRowProps {
  item: SetupChecklistItem;
  /** Whether a change to this item is being saved. */
  isBusy: boolean;
  /** Opens the dialog that marks a manual item as done. */
  onMark: () => void;
  /** Takes the mark on a manual item back. */
  onUndo: () => void;
}

/**
 * One checklist item: what to do while it is open, and who marked it once it is done.
 *
 * @param props - The item and its actions.
 * @returns A list item.
 */
const ChecklistRow: React.FC<ChecklistRowProps> = ({ item, isBusy, onMark, onUndo }) => {
  const isDone = item.state === "done";
  // Engage only sees that something is set up. Whether it works is a check, which can still fail.
  const look = isDone && !item.manual ? SET_UP : ITEM_STATES[item.state];
  let message: React.ReactNode = null;
  if (item.state === "todo") {
    message = item.todo;
  } else if (item.state === "unknown") {
    message = "Engage could not find out. Run engage_doctor on the server for the reason.";
  } else if (item.acknowledged_at) {
    message = `Marked by ${item.acknowledged_by ?? "a former member"} on ${formatTime(item.acknowledged_at)}.${item.note ? ` ${item.note}` : ""}`;
  }

  return (
    <StatusRow
      title={item.title}
      look={look}
      actions={
        <>
          {!isDone && <DocLink href={item.doc_url} label="How to do this" about={item.title} />}
          {item.key === "email" && <TestEmailButton />}
          {item.manual && item.state === "todo" && (
            <Button variant="outline" aria-label={`Mark as done: ${item.title}`} onClick={onMark}>
              Mark as done
            </Button>
          )}
          {item.manual && isDone && (
            <Button
              variant="tertiary"
              aria-label={`Undo: ${item.title}`}
              isLoading={isBusy}
              onClick={onUndo}
            >
              Undo
            </Button>
          )}
        </>
      }
    >
      {message}
    </StatusRow>
  );
};

/**
 * Sends a test email to the signed-in staff member and says what to look for.
 *
 * @returns The button, with the result under it.
 */
const TestEmailButton: React.FC = () => {
  const { user } = useAuth();
  const send = useSendTestEmail();

  return (
    <div className="flex flex-col items-start gap-2 sm:max-w-xs">
      <Button variant="outline" isLoading={send.isPending} onClick={() => send.mutate()}>
        Send a test email
      </Button>
      <p role="status" className="text-small text-text empty:hidden">
        {send.isSuccess &&
          `The email to ${user?.email ?? "you"} is on its way. If it does not arrive in a few minutes, check the email settings and that the background worker is running.`}
      </p>
      {send.isError && (
        <p role="alert" className="text-small text-danger-text">
          {requestErrorMessage(send.error)}
        </p>
      )}
    </div>
  );
};

/** Props for {@link MarkDoneForm}. */
interface MarkDoneFormProps {
  /** Why the last try failed, if it did. */
  error: Error | null;
  isSaving: boolean;
  onCancel: () => void;
  /** Saves the item with this note, which can be empty. */
  onSave: (note: string) => void;
}

/**
 * The optional note for a manual checklist item. It is a component of its own, so that each item
 * starts with an empty note.
 *
 * @param props - The state of the save and the two actions.
 * @returns The form for the dialog.
 */
const MarkDoneForm: React.FC<MarkDoneFormProps> = ({ error, isSaving, onCancel, onSave }) => {
  const noteId = useId();
  const [note, setNote] = useState("");

  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        onSave(note.trim());
      }}
    >
      <FormField
        id={noteId}
        label="Note"
        optional
        hint="For example, when you last checked it. All campus staff can read it, so leave out names and passwords."
      >
        {(a11y) => (
          <textarea
            {...a11y}
            rows={3}
            maxLength={NOTE_MAX}
            value={note}
            onChange={(event) => setNote(event.target.value)}
            className={controlClassName}
          />
        )}
      </FormField>
      {error && <Alert variant="danger">{requestErrorMessage(error)}</Alert>}
      <div className="flex items-center justify-end gap-2 border-t border-border pt-4">
        <Button variant="outline" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" isLoading={isSaving}>
          Mark as done
        </Button>
      </div>
    </form>
  );
};

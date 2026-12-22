import { screen, waitFor } from "@testing-library/react";
import userEvent, { type UserEvent } from "@testing-library/user-event";
import type React from "react";
import { useRef, useState } from "react";
import { describe, expect, it } from "vitest";
import { renderWithProviders } from "../../test/render";
import { Modal } from "./Modal";

/** A page with a focusable element on each side of the dialog, so an escaped Tab is visible. */
function Page({ focusName = false }: { focusName?: boolean }): React.ReactElement {
  const [isOpen, setIsOpen] = useState(false);
  const nameRef = useRef<HTMLInputElement>(null);
  return (
    <>
      <button type="button" onClick={() => setIsOpen(true)}>
        Edit club
      </button>
      <Modal
        isOpen={isOpen}
        onClose={() => setIsOpen(false)}
        title="Club details"
        initialFocusRef={focusName ? nameRef : undefined}
      >
        <input ref={nameRef} aria-label="Name" />
        <button type="button">Save</button>
      </Modal>
      <button type="button">After</button>
    </>
  );
}

const closeButton = (): HTMLElement => screen.getByRole("button", { name: "Close modal" });

/** Opens the dialog from its trigger and waits for focus to move into it. */
async function openDialog(): Promise<UserEvent> {
  const user = userEvent.setup();
  renderWithProviders(<Page />);
  await user.click(screen.getByRole("button", { name: "Edit club" }));
  await waitFor(() => expect(closeButton()).toHaveFocus());
  return user;
}

describe("Modal", () => {
  it("opens as a dialog named by its title, with focus on Close", async () => {
    renderWithProviders(<Page />);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Edit club" }));

    expect(screen.getByRole("dialog", { name: "Club details" })).toHaveAttribute(
      "aria-modal",
      "true",
    );
    await waitFor(() => expect(closeButton()).toHaveFocus());
  });

  it("focuses the element the caller asks for instead of Close", async () => {
    renderWithProviders(<Page focusName />);

    await userEvent.click(screen.getByRole("button", { name: "Edit club" }));

    await waitFor(() => expect(screen.getByRole("textbox", { name: "Name" })).toHaveFocus());
  });

  it("keeps Tab inside the dialog in both directions", async () => {
    const user = await openDialog();
    const save = screen.getByRole("button", { name: "Save" });

    await user.tab({ shift: true });
    expect(save).toHaveFocus();

    await user.tab();
    expect(closeButton()).toHaveFocus();

    await user.tab();
    expect(screen.getByRole("textbox", { name: "Name" })).toHaveFocus();
  });

  it("brings focus back into the dialog when it was lost", async () => {
    const user = await openDialog();
    closeButton().blur();
    expect(document.body).toHaveFocus();

    await user.tab();

    expect(closeButton()).toHaveFocus();
  });

  it.each([
    ["Escape", (user: UserEvent) => user.keyboard("{Escape}")],
    ["the Close button", (user: UserEvent) => user.click(closeButton())],
  ])("closes with %s and returns focus to the trigger", async (_name, close) => {
    const user = await openDialog();
    const dialog = screen.getByRole("dialog");

    await close(user);

    await waitFor(() => expect(dialog).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Edit club" })).toHaveFocus();
  });
});

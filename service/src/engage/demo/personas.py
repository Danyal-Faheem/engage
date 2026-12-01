"""The fictional people that demo mode can sign in as, and the accounts the seed gives them."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Persona:
    """One demo sign-in: the key the page sends, and the account it becomes.

    Attributes:
        key: Short key the sign-in request names, such as ``student``.
        email: Email of the seeded account. Only seeded accounts can be signed in as.
        name: Display name the seed gives the account.
    """

    key: str
    email: str
    name: str


STUDENT = Persona(key="student", email="ada.learner@example.edu", name="Ada Learner")
OFFICER = Persona(key="officer", email="omar.officer@example.edu", name="Omar Officer")
STAFF = Persona(key="staff", email="sam.staffer@example.edu", name="Sam Staffer")

PERSONAS: tuple[Persona, ...] = (STUDENT, OFFICER, STAFF)
PERSONAS_BY_KEY: dict[str, Persona] = {persona.key: persona for persona in PERSONAS}

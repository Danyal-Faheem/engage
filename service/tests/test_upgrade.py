"""Model defaults the upgrade relies on, and the upgrade checker's own logic.

The end-to-end upgrade from the previous release runs in service/scripts/verify_upgrade.py,
because pytest always builds a fresh test database and cannot see upgraded data.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from engage.accounts.models import User
from engage.organizations.models import Membership, Organization

UPGRADE_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "verify_upgrade.py"


def _load_upgrade_script() -> ModuleType:
    """Import the standalone upgrade checker from its file path.

    Returns:
        The loaded module.
    """
    spec = importlib.util.spec_from_file_location("verify_upgrade", UPGRADE_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Dataclasses look up their module in sys.modules while the class body is executed.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> None:
    """Run a git command in a temporary repository, without the developer's identity or signing.

    Args:
        repo: Repository to run in.
        args: Arguments passed to git.
    """
    config = ("user.name=Test", "user.email=test@example.test", "commit.gpgsign=false")
    options = [part for item in (*config, "tag.gpgsign=false") for part in ("-c", item)]
    subprocess.run(["git", "-C", str(repo), *options, *args], check=True, capture_output=True)


def _repo_with_commits(repo: Path, *commits: tuple[str, ...]) -> Path:
    """Create a repository with one empty commit per argument, each with its tags.

    Args:
        repo: Directory to create.
        commits: The tags of each commit, oldest first.

    Returns:
        The repository path.
    """
    repo.mkdir()
    _git(repo, "init", "--quiet")
    for tags in commits:
        _git(repo, "commit", "--quiet", "--allow-empty", "-m", "change")
        for tag in tags:
            _git(repo, "tag", "-a", tag, "-m", tag)
    return repo


@pytest.mark.django_db
def test_upgrade_model_field_defaults() -> None:
    """Verify that new fields on Organization, Membership, and User have correct defaults."""
    user = User.objects.create_user(email="upgrade_test_user@campus.edu")
    assert user.share_course_signals is True

    user.refresh_from_db()
    assert user.share_course_signals is True

    org = Organization.objects.create(
        slug="upgrade-test-org",
        name="Upgrade Test Organization",
    )
    assert org.kind == Organization.Kind.CLUB
    assert org.kind == "club"

    org.refresh_from_db()
    assert org.kind == Organization.Kind.CLUB

    membership = Membership.objects.create(
        organization=org,
        user=user,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
    )
    assert membership.origin == Membership.Origin.MANUAL
    assert membership.origin == "manual"

    membership.refresh_from_db()
    assert membership.origin == Membership.Origin.MANUAL


@pytest.mark.django_db
def test_upgrade_explicit_values_override_defaults() -> None:
    """Verify that course_space, sync origin, and disabled signals persist accurately."""
    user = User.objects.create_user(
        email="privacy_conscious_user@campus.edu",
        share_course_signals=False,
    )
    assert user.share_course_signals is False
    user.refresh_from_db()
    assert user.share_course_signals is False

    course_space = Organization.objects.create(
        slug="course-cs101-space",
        name="CS101 Course Space",
        kind=Organization.Kind.COURSE_SPACE,
        visibility=Organization.Visibility.UNLISTED,
    )
    assert course_space.kind == Organization.Kind.COURSE_SPACE
    course_space.refresh_from_db()
    assert course_space.kind == Organization.Kind.COURSE_SPACE

    sync_membership = Membership.objects.create(
        organization=course_space,
        user=user,
        role=Membership.Role.MEMBER,
        state=Membership.State.ACTIVE,
        origin=Membership.Origin.SYNC,
    )
    assert sync_membership.origin == Membership.Origin.SYNC
    sync_membership.refresh_from_db()
    assert sync_membership.origin == Membership.Origin.SYNC


def test_upgrade_count_comparison_reports_loss_and_gain() -> None:
    """A dropped row, an added row and a missing table must each be reported."""
    upgrade = _load_upgrade_script()
    before = {"users": 3, "memberships": 5, "events": 2}

    assert upgrade.find_count_changes(before, dict(before)) == []
    assert upgrade.find_count_changes(before, {**before, "memberships": 0}) == [
        "memberships: 5 before, 0 after"
    ]
    assert upgrade.find_count_changes(before, {**before, "events": 3}) == [
        "events: 2 before, 3 after"
    ]
    assert upgrade.find_count_changes(before, {"users": 3, "memberships": 5}) == [
        "events: 2 before, None after"
    ]
    assert upgrade.find_count_changes(before, {**before, "new_table": 4}) == []


@pytest.mark.parametrize(
    ("commits", "expected"),
    [
        ((("v0.1.0",), ("v0.2.0",), ()), "v0.2.0"),
        ((("v0.1.0",), ("v0.2.0",)), "v0.1.0"),
        ((("v0.1.0",), ("v0.2.0-rc.1",), ("v0.2.0-rc.2",)), "v0.1.0"),
        ((("v0.1.0",), ("v0.2.0-rc.1", "v0.2.0")), "v0.1.0"),
    ],
    ids=["after a release", "on a release", "on a pre-release", "release and pre-release"],
)
def test_upgrade_baseline_is_the_release_before_this_commit(
    tmp_path: Path, commits: tuple[tuple[str, ...], ...], expected: str
) -> None:
    """A release is never compared with itself, and a pre-release is never the baseline."""
    repo = _repo_with_commits(tmp_path / "repo", *commits)

    assert _load_upgrade_script().find_previous_release(repo) == expected


@pytest.mark.parametrize("shallow", [False, True], ids=["no tags", "shallow clone of a release"])
def test_upgrade_without_an_earlier_release_says_what_to_do(tmp_path: Path, shallow: bool) -> None:
    """A clone without the previous tag stops with the ways to get one."""
    upgrade = _load_upgrade_script()
    if shallow:
        source = _repo_with_commits(tmp_path / "source", ("v0.1.0",), ("v0.2.0",))
        _git(tmp_path, "clone", "--quiet", "--depth=1", f"file://{source}", "repo")
    else:
        _repo_with_commits(tmp_path / "repo", (), ())

    with pytest.raises(upgrade.UpgradeCheckError) as caught:
        upgrade.find_previous_release(tmp_path / "repo")

    for hint in ("git fetch --tags", "--unshallow", "fetch-depth: 0", "--baseline"):
        assert hint in str(caught.value)


def test_upgrade_refuses_a_baseline_newer_than_the_checkout() -> None:
    """A checkout without some of the baseline's migrations is refused; an equal one passes."""
    upgrade = _load_upgrade_script()
    older, baseline = (
        upgrade.Snapshot(engage_file="", counts={}, migrations=count) for count in (4, 5)
    )

    upgrade.require_not_older(baseline, baseline)
    with pytest.raises(upgrade.UpgradeCheckError, match="newer than this checkout"):
        upgrade.require_not_older(baseline, older)

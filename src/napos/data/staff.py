"""Persist staff accounts, setup state, and passcode or discount-code controls."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from datetime import UTC, datetime

from ..domain.access import Person
from ..domain.discount import CODE, DEFAULT_STAFF_LIMIT, PERCENT_POINTS, STAFF, Discount
from .database import Connection, transaction


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class StaffStore:
    """Persistence for staff accounts, setup state, and passcode or discount-code controls."""

    def __init__(self, connection: Connection, clock: Callable[[], str] = _now) -> None:
        self.db = connection
        self.clock = clock

    # ----- discount codes -----

    def code_tries(self) -> tuple[int, float, float]:
        """Wrong discount codes so far, when the next may be tried, and when the last was."""
        row = self.db.execute("SELECT value FROM setting WHERE name = 'codes.tries'").fetchone()
        if not row:
            return 0, 0.0, 0.0
        count, until, last = json.loads(row[0])
        return count, until, last

    def put_code_tries(self, count: int, until: float, last: float) -> None:
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO setting VALUES ('codes.tries', ?) ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (json.dumps([count, until, last]),),
            )

    def discount_codes(self) -> dict[str, Discount]:
        rows = self.db.execute("SELECT code, points, amount FROM discount_code ORDER BY rowid")
        return {code: Discount(CODE + code, points, amount) for code, points, amount in rows}

    def put_discount_code(self, code: str, discount: Discount) -> None:
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO discount_code VALUES (?, ?, ?) ON CONFLICT(code) DO UPDATE SET"
                " points = excluded.points, amount = excluded.amount",
                (code, discount.points, discount.amount),
            )

    def remove_discount_code(self, code: str) -> None:
        with transaction(self.db):
            self.db.execute("DELETE FROM discount_code WHERE code = ?", (code,))

    # ----- staff accounts -----

    def people(self) -> list[Person]:
        rows = self.db.execute(
            "SELECT name, admin, passcode, failures, locked_until, active FROM person ORDER BY rowid"
        )
        return [
            Person(name, bool(admin), passcode, failures, until, bool(active))
            for name, admin, passcode, failures, until, active in rows
        ]

    def put_person(self, person: Person) -> None:
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO person (name, admin, passcode, failures, locked_until, active)"
                " VALUES (?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(name) DO UPDATE SET admin = excluded.admin,"
                " passcode = excluded.passcode, failures = excluded.failures,"
                " locked_until = excluded.locked_until, active = excluded.active",
                (person.name, person.admin, person.passcode, person.failures, person.locked_until, person.active),
            )

    def put_people(self, people: Iterable[Person]) -> None:
        with transaction(self.db):
            for person in people:
                self.put_person(person)

    def rename_person(self, old_name: str, new_name: str) -> None:
        with transaction(self.db):
            changed = self.db.execute("UPDATE person SET name = ? WHERE name = ?", (new_name, old_name)).rowcount
            if changed != 1:
                raise ValueError(f"there is no person called {old_name!r}")
            # Baskets still to be sold are theirs under the new name. Saved sales keep the name they had.
            for table in ("parked_cart", "pending_checkout"):
                self.db.execute(f"UPDATE {table} SET clerk = ? WHERE clerk = ?", (new_name, old_name))
            # A staff discount on an unsaved basket is attributed to its clerk by
            # label; move that attribution too, or resume would clear a discount
            # their own limit allowed. Saved sale labels are history and stay.
            for table in ("parked_cart", "parked_line", "pending_checkout", "pending_line"):
                self.db.execute(
                    f"UPDATE {table} SET discount_label = ? WHERE discount_label = ?",
                    (STAFF + new_name, STAFF + old_name),
                )
            # Follow the person without rewriting the immutable authorisation record.
            self.db.execute("UPDATE payout_limit_owner SET name = ? WHERE name = ?", (new_name, old_name))
            # Their own payout and discount limits move with them.
            for setting in ("payouts.clerk_own", "staff_discount.own"):
                row = self.db.execute("SELECT value FROM setting WHERE name = ?", (setting,)).fetchone()
                own = json.loads(str(row[0]) if row and row[0] else "{}")
                if old_name in own:
                    own[new_name] = own.pop(old_name)
                    self.db.execute("INSERT OR REPLACE INTO setting VALUES (?, ?)", (setting, json.dumps(own)))
            row = self.db.execute("SELECT value FROM setting WHERE name = 'refunds.clerk_allow'").fetchone()
            allowed = json.loads(str(row[0]) if row and row[0] else "[]")
            if old_name in allowed:
                allowed = [new_name if one == old_name else one for one in allowed]
                self.db.execute(
                    "INSERT OR REPLACE INTO setting VALUES (?, ?)", ("refunds.clerk_allow", json.dumps(allowed))
                )

    # ----- setup state -----

    def initialised(self) -> bool:
        return self.db.execute("SELECT 1 FROM setting WHERE name = 'setup.done'").fetchone() is not None

    def mark_initialised(self) -> None:
        with transaction(self.db):
            self.db.execute("INSERT INTO setting VALUES ('setup.done', '1')")

    def recovery_confirmed(self) -> bool:
        """Whether the owner has said that the recovery key is written down, and an admin has a passcode.

        A till upgraded from before there were passcodes may have the first without the second.
        """
        found = self.db.execute(
            "SELECT 1 FROM setting WHERE name = 'setup.recovery_confirmed'"
            " AND EXISTS (SELECT 1 FROM person WHERE admin AND active AND passcode <> '')"
        ).fetchone()
        return found is not None

    def finish_setup(self, admin: Person) -> None:
        """Save the admin's first passcode and mark that the recovery key is written down."""
        with transaction(self.db):
            self.put_person(admin)
            self.db.execute("INSERT INTO setting VALUES ('setup.recovery_confirmed', '1') ON CONFLICT(name) DO NOTHING")

    # ----- passcode and staff-discount controls -----

    def staff_discount_limit(self) -> int:
        row = self.db.execute("SELECT value FROM setting WHERE name = 'staff_discount.limit'").fetchone()
        return int(row[0]) if row is not None else DEFAULT_STAFF_LIMIT

    def put_staff_discount_limit(self, limit: int) -> None:
        if not 0 <= limit <= PERCENT_POINTS:
            raise ValueError("the staff discount limit must be from 0 to 100 percent")
        with transaction(self.db):
            if self.db.execute("SELECT 1 FROM pending_checkout LIMIT 1").fetchone():
                raise ValueError("Finish or reverse the unfinished checkout first.")
            self.db.execute(
                "INSERT INTO setting VALUES ('staff_discount.limit', ?)"
                " ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                (str(limit),),
            )

    def staff_discount_limit_for_labels(self, labels: Iterable[str]) -> int:
        """The widest staff limit among everyone's and the clerks named in discount labels.

        A staff discount is attributed to the clerk who gave it, so their own
        higher allowance still covers it when another clerk finishes the sale.
        """
        row = self.db.execute("SELECT value FROM setting WHERE name = 'staff_discount.own'").fetchone()
        own = json.loads(str(row[0])) if row and row[0] else {}
        limits = [self.staff_discount_limit()]
        limits += [int(own[label[len(STAFF) :]]) for label in labels if label[len(STAFF) :] in own]
        return max(limits)

    def custom_amount_passcode(self) -> bool:
        """Whether custom amounts need the admin passcode. They do until the owner switches it off."""
        row = self.db.execute("SELECT value FROM setting WHERE name = 'custom_amount.passcode'").fetchone()
        return row is None or row[0] != "0"

    def put_custom_amount_passcode(self, required: bool) -> None:
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO setting VALUES ('custom_amount.passcode', ?)"
                " ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                ("1" if required else "0",),
            )

    def drawer_passcode(self) -> bool:
        """Whether drawer events need the admin passcode. They do until the owner switches it off."""
        row = self.db.execute("SELECT value FROM setting WHERE name = 'drawer.passcode'").fetchone()
        return row is None or row[0] != "0"

    def put_drawer_passcode(self, required: bool) -> None:
        with transaction(self.db):
            self.db.execute(
                "INSERT INTO setting VALUES ('drawer.passcode', ?)"
                " ON CONFLICT(name) DO UPDATE SET value = excluded.value",
                ("1" if required else "0",),
            )

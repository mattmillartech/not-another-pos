"""Save and load payees, their rates and what they were paid."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from ..domain.payouts import CASH, Order, Payee, PayeeKind, PayeeTotal, Payout, Rate
from .database import like_pattern, transaction
from .store import Store

COLUMNS = (
    "p.id, p.at, p.payee_id, p.payee, p.kind, p.rate, p.unit, p.quantity, p.amount, p.paid, p.source, p.note,"
    " p.clerk, p.authorised_by, p.reverses, (SELECT r.id FROM payout r WHERE r.reverses = p.id)"
)
# Seconds rather than text, so that the offset a time was written with does not matter.
IN_PERIOD = "CAST(strftime('%s', p.at) AS INTEGER) >= ? AND CAST(strftime('%s', p.at) AS INTEGER) < ?"


@dataclass(frozen=True)
class Receipt:
    """One lot of stock received."""

    id: int
    at: str
    product: str
    quantity: int
    note: str
    unit: str = ""


class PayoutStore:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.db = store.db
        self._unpaid: tuple[tuple[int, int, int], tuple[Receipt, ...]] | None = None

    # ----- who is paid, and at what rate -----

    def kinds(self) -> list[PayeeKind]:
        rows = self.db.execute("SELECT id, name, brings_stock, active FROM payee_kind ORDER BY id").fetchall()
        return [PayeeKind(number, name, bool(stock), bool(active)) for number, name, stock, active in rows]

    def payees(self) -> list[Payee]:
        rows = self.db.execute("SELECT id, kind_id, name, active FROM payee").fetchall()
        found = [Payee(number, kind, name, bool(active)) for number, kind, name, active in rows]
        return sorted(found, key=lambda payee: (payee.name.casefold(), payee.id))

    def rates(self) -> list[Rate]:
        rows = self.db.execute("SELECT id, unit, cents, kind_id, active FROM payout_rate ORDER BY id").fetchall()
        return [Rate(number, unit, cents, kind, bool(active)) for number, unit, cents, kind, active in rows]

    def put_kind(self, kind: PayeeKind) -> int:
        """Add a kind of payee (id 0) or change one. Returns its id."""
        return self._put(
            "payee_kind", kind.id, name=kind.name, brings_stock=int(kind.brings_stock), active=int(kind.active)
        )

    def put_payee(self, payee: Payee) -> int:
        return self._put("payee", payee.id, kind_id=payee.kind_id, name=payee.name, active=int(payee.active))

    def put_rate(self, rate: Rate) -> int:
        return self._put(
            "payout_rate", rate.id, kind_id=rate.kind_id, unit=rate.unit, cents=rate.cents, active=int(rate.active)
        )

    def paid(self, payee_id: int) -> bool:
        """Whether this payee is on any payout."""
        return self.db.execute("SELECT 1 FROM payout WHERE payee_id = ?", (payee_id,)).fetchone() is not None

    def delete(self, table: str, number: int) -> None:
        with transaction(self.db):
            self.db.execute(f"DELETE FROM {table} WHERE id = ?", (number,))

    def _put(self, table: str, number: int, **values: object) -> int:
        with transaction(self.db):
            if not number:
                marks = ", ".join("?" for _ in values)
                added = self.db.execute(
                    f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks})", tuple(values.values())
                )
                return int(added.lastrowid)
            sets = ", ".join(f"{name} = ?" for name in values)
            changed = self.db.execute(f"UPDATE {table} SET {sets} WHERE id = ?", (*values.values(), number))
            if not changed.rowcount:
                raise ValueError("that is no longer there")
        return number

    # ----- payouts -----

    def payout(self, number: int) -> Payout:
        row = self.db.execute(f"SELECT {COLUMNS} FROM payout p WHERE p.id = ?", (number,)).fetchone()
        if not row:
            raise ValueError("there is no such payout")
        return Payout(*row)

    def _for_request(self, request: str) -> Payout | None:
        row = self.db.execute(f"SELECT {COLUMNS} FROM payout p WHERE p.request = ?", (request,)).fetchone()
        return Payout(*row) if row else None

    def recorded(self, request: str) -> bool:
        return self._for_request(request) is not None

    def save(self, request: str, order: Order, paid: int, clerk: str, authorised_by: str) -> tuple[Payout, bool]:
        """Record a payout with the stock it paid for, all or nothing, and say whether it is new.

        Repeating a request writes nothing and returns the first record.
        """
        with transaction(self.db):
            found = self._for_request(request)
            if found:
                same = (found.payee_id, found.amount, found.paid, found.source, found.note)
                if found.reverses or same != (order.payee_id, order.amount, paid, order.source, order.note):
                    raise ValueError("that request already recorded something else")
                return found, False
            who = self.db.execute(
                "SELECT payee.name, payee_kind.name FROM payee JOIN payee_kind ON payee_kind.id = payee.kind_id"
                " WHERE payee.id = ?",
                (order.payee_id,),
            ).fetchone()
            if not who:
                raise ValueError("that payee is no longer there")
            number = self._insert(
                request, order.payee_id, *who, order.rate, order.unit, order.quantity, order.amount, paid,
                order.source, order.note, clerk, authorised_by, None,
            )  # fmt: skip
            receipts = list(order.receipts)
            for key, quantity in order.received:
                receipts.append(self.store.receive(key, quantity, who[0]))
            for movement in receipts:
                self.db.execute("INSERT INTO payout_receipt VALUES (?, ?)", (number, movement))
            return self.payout(number), True

    def reverse(self, request: str, number: int, clerk: str, reason: str, authorised_by: str) -> tuple[Payout, bool]:
        """Add the entry that undoes a payout. Stock it brought stays as it is."""
        with transaction(self.db):
            found = self._for_request(request)
            if found:
                if found.reverses != number:
                    raise ValueError("that request already recorded something else")
                return found, False
            wrong = self.payout(number)
            if wrong.reverses:
                raise ValueError("a reversal cannot be reversed; make the payout again instead")
            if wrong.reversed_by:
                raise ValueError("that payout is already reversed")
            added = self._insert(
                request, wrong.payee_id, wrong.payee, wrong.kind, wrong.rate, wrong.unit, wrong.quantity,
                -wrong.amount, -wrong.paid, wrong.source, reason, clerk, authorised_by, number,
            )  # fmt: skip
            return self.payout(added), True

    def _insert(self, request: str, *values: object) -> int:
        added = self.db.execute(
            "INSERT INTO payout (request, at, payee_id, payee, kind, rate, unit, quantity, amount, paid, source,"
            " note, clerk, authorised_by, reverses) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (request, self.store.clock(), *values),
        )
        return int(added.lastrowid)

    # ----- looking back -----

    def _history_where(
        self,
        bounds: tuple[int, int],
        payee: str = "",
        kind: str = "",
        source: str = "",
    ) -> tuple[str, list[object]]:
        clauses = [IN_PERIOD]
        params: list[object] = [*bounds]
        if cleaned := payee.strip():
            # By the name on the payout, or by the payee's name now, which finds what they were paid under others.
            clauses.append(
                "(p.payee LIKE ? ESCAPE '\\' OR p.payee_id IN (SELECT id FROM payee WHERE name LIKE ? ESCAPE '\\'))"
            )
            params += [like_pattern(cleaned)] * 2
        if kind:
            clauses.append("p.kind = ?")
            params.append(kind)
        if source:
            clauses.append("p.source = ?")
            params.append(source)
        return " AND ".join(clauses), params

    def between(
        self,
        bounds: tuple[int, int],
        limit: int,
        offset: int = 0,
        *,
        payee: str = "",
        kind: str = "",
        source: str = "",
    ) -> list[Payout]:
        """Payouts and reversals made in a period, newest first."""
        where, params = self._history_where(bounds, payee, kind, source)
        rows = self.db.execute(
            f"SELECT {COLUMNS} FROM payout p WHERE {where} ORDER BY p.id DESC LIMIT ? OFFSET ?",
            (*params, limit, offset),
        ).fetchall()
        return [Payout(*row) for row in rows]

    def paid_by(self, clerk: str, bounds: tuple[int, int]) -> int:
        """Apply the current owner of each limit to immutable, unreversed payouts."""
        row = self.db.execute(
            "SELECT coalesce(sum(p.paid), 0) FROM payout_limit_owner o JOIN payout p ON p.id = o.payout_id"
            f" WHERE o.name = ? AND {IN_PERIOD} AND p.reverses IS NULL"
            " AND NOT EXISTS (SELECT 1 FROM payout r WHERE r.reverses = p.id)",
            (clerk, *bounds),
        ).fetchone()
        return int(row[0])

    def all_between(
        self,
        bounds: tuple[int, int],
        *,
        payee: str = "",
        kind: str = "",
        source: str = "",
    ) -> list[Payout]:
        """All matching payouts and reversals in a period, oldest first, for CSV export."""
        where, params = self._history_where(bounds, payee, kind, source)
        rows = self.db.execute(
            f"SELECT {COLUMNS} FROM payout p WHERE {where} ORDER BY p.id",
            params,
        ).fetchall()
        return [Payout(*row) for row in rows]

    def kinds_between(self, bounds: tuple[int, int]) -> list[str]:
        """Distinct payout kinds recorded in a period, in first-appearance order."""
        rows = self.db.execute(
            f"SELECT p.kind FROM payout p WHERE {IN_PERIOD} AND p.kind <> '' GROUP BY p.kind ORDER BY min(p.id)",
            bounds,
        ).fetchall()
        return [str(row[0]) for row in rows]

    def count(
        self,
        bounds: tuple[int, int],
        *,
        payee: str = "",
        kind: str = "",
        source: str = "",
    ) -> int:
        where, params = self._history_where(bounds, payee, kind, source)
        return int(self.db.execute(f"SELECT count(*) FROM payout p WHERE {where}", params).fetchone()[0])

    def totals(
        self,
        bounds: tuple[int, int],
        *,
        payee: str = "",
        kind: str = "",
        source: str = "",
    ) -> list[PayeeTotal]:
        """What each payee was paid in a period, under the name of their latest payout in it."""
        where, params = self._history_where(bounds, payee, kind, source)
        rows = self.db.execute(
            "SELECT p.payee, p.kind, sum(CASE WHEN p.source = ? THEN p.paid ELSE 0 END),"
            " sum(CASE WHEN p.source = ? THEN 0 ELSE p.paid END), max(p.id)"
            f" FROM payout p WHERE {where} GROUP BY p.payee_id",
            (CASH, CASH, *params),
        ).fetchall()
        found = [PayeeTotal(payee, kind, cash, other) for payee, kind, cash, other, _ in rows]
        return sorted(found, key=lambda total: (total.payee.casefold(), total.kind.casefold()))

    # ----- the stock payouts pay for -----

    def _receipts(self, where: str, values: tuple[object, ...]) -> list[Receipt]:
        rows = self.db.execute(
            "SELECT m.id, m.at, product.name, m.quantity, m.note, product.unit FROM stock_movement m"
            f" JOIN product ON product.key = m.product_key WHERE m.kind = 'received' AND {where}",
            values,
        ).fetchall()
        return [Receipt(*row) for row in rows]

    def unpaid_receipts(self, limit: int = 100, *, include: Collection[int] = ()) -> list[Receipt]:
        """The latest stock received that no standing payout has paid for, newest first.

        When ``include`` is given, any unpaid receipts with those movement IDs that fall outside
        the latest ``limit`` rows are fetched and merged in descending ID order so preselected
        receipts remain visible for review and deselection.
        """
        # Never cache an uncommitted snapshot. A rollback need not advance total_changes.
        db = self.store.db
        stamp = None
        rows: list[Receipt] | None = None
        if not db.in_transaction and limit == 100:
            stamp = (db.total_changes, int(db.execute("PRAGMA data_version").fetchone()[0]), limit)
            if self._unpaid is not None and self._unpaid[0] == stamp:
                rows = list(self._unpaid[1])
        if rows is None:
            fetched = self.db.execute(
                "SELECT m.id, m.at, product.name, m.quantity, m.note, product.unit"
                " FROM unpaid_stock_receipt u"
                " JOIN stock_movement m ON m.id = u.movement_id"
                " JOIN product ON product.key = m.product_key"
                " ORDER BY u.movement_id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            rows = [Receipt(*row) for row in fetched]
            if stamp is not None:
                self._unpaid = stamp, tuple(rows)
        if include:
            present = {r.id for r in rows}
            missing = sorted(set(include) - present)
            if missing:
                extra: list[Receipt] = []
                for start in range(0, len(missing), 500):
                    chunk = missing[start : start + 500]
                    marks = ", ".join("?" for _ in chunk)
                    fetched_extra = self.db.execute(
                        "SELECT m.id, m.at, product.name, m.quantity, m.note, product.unit"
                        " FROM unpaid_stock_receipt u"
                        " JOIN stock_movement m ON m.id = u.movement_id"
                        " JOIN product ON product.key = m.product_key"
                        f" WHERE u.movement_id IN ({marks})",
                        tuple(chunk),
                    ).fetchall()
                    extra.extend(Receipt(*row) for row in fetched_extra)
                if extra:
                    rows = sorted([*rows, *extra], key=lambda r: r.id, reverse=True)
        return rows

    def receipts_for(self, number: int) -> list[Receipt]:
        return self._receipts(
            "m.id IN (SELECT movement_id FROM payout_receipt WHERE payout_id = ?) ORDER BY m.id", (number,)
        )

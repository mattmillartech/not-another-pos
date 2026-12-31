"""Store and query canonical customer profiles and their purchase/invoice/refund history."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..domain.customers import (
    Customer,
    CustomerPurchase,
    CustomerSummary,
    tidy_customer_name,
    tidy_customer_note,
    tidy_email,
    tidy_phone,
)
from .database import like_pattern, transaction
from .invoices import OWED, _returned, _settled

if TYPE_CHECKING:
    from .store import Store

_UNSET = object()
_CUSTOMER_ORDER = "c.latest_sale DESC, c.name COLLATE NOCASE"


def customer_like_predicate(text: str, alias: str = "") -> tuple[str, tuple[str, str, str]]:
    """Return a SQLite LIKE predicate and parameters matching customer name, phone, or email."""
    prefix = f"{alias}." if alias else ""
    pattern = like_pattern(text)
    predicate = (
        f"({prefix}name LIKE ? ESCAPE '\\' OR {prefix}phone LIKE ? ESCAPE '\\' OR {prefix}email LIKE ? ESCAPE '\\')"
    )
    return predicate, (pattern, pattern, pattern)


class CustomerStore:
    """Encrypted SQLite persistence for the canonical customer directory."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.db = store.db

    def _where(self, query: str = "", *, active_only: bool = False, alias: str = "") -> tuple[str, list[object]]:
        prefix = f"{alias}." if alias else ""
        clauses: list[str] = []
        params: list[object] = []
        if active_only:
            clauses.append(f"{prefix}active = 1")
        cleaned = query.strip()
        if cleaned:
            predicate, like_params = customer_like_predicate(cleaned, alias=alias)
            clauses.append(predicate)
            params.extend(like_params)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        return where, params

    def _customers_unicode(self, needle: str) -> list[str]:
        rows = self.db.execute(
            f"SELECT c.name, c.phone, c.email FROM customer c WHERE c.active = 1 ORDER BY {_CUSTOMER_ORDER}",
        ).fetchall()
        return [
            str(name)
            for name, phone, email in rows
            if needle in str(name).casefold() or needle in str(phone).casefold() or needle in str(email).casefold()
        ]

    def recent_active_names(self, query: str = "") -> list[str]:
        """Active customers from the unified directory, matching name, phone, or email; recently used first."""
        cleaned = query.strip()
        if cleaned and not cleaned.isascii():
            return self._customers_unicode(cleaned.casefold())
        where, params = self._where(cleaned, active_only=True, alias="c")
        rows = self.db.execute(
            f"SELECT c.name FROM customer c{where} ORDER BY {_CUSTOMER_ORDER}",
            params,
        ).fetchall()
        return [str(name) for (name,) in rows]

    def recent_active_page(self, query: str = "", limit: int = 4, offset: int = 0) -> tuple[list[str], int]:
        """One page of active directory customers and total matching count; recently used first."""
        if limit <= 0:
            return [], 0
        offset = max(offset, 0)
        cleaned = query.strip()
        if cleaned and not cleaned.isascii():
            matched = self._customers_unicode(cleaned.casefold())
            total = len(matched)
            if not total:
                return [], 0
            if offset >= total:
                offset = ((total - 1) // limit) * limit
            return matched[offset : offset + limit], total
        where, params = self._where(cleaned, active_only=True, alias="c")
        # A window count forces SQLite to materialise and sort every matching row.
        # Keep the total in the same snapshot, independent of the indexed page walk.
        page_sql = f"SELECT c.name FROM customer c{where} ORDER BY {_CUSTOMER_ORDER} LIMIT ? OFFSET ?"
        sql = (
            f"SELECT c.name, (SELECT count(*) FROM customer c{where}) FROM customer c{where} "
            f"ORDER BY {_CUSTOMER_ORDER} LIMIT ? OFFSET ?"
        )
        rows = self.db.execute(sql, (*params, *params, limit, offset)).fetchall()
        if rows:
            return [str(name) for name, _ in rows], int(rows[0][1])
        if offset == 0:
            return [], 0
        total = int(self.db.execute(f"SELECT count(*) FROM customer c{where}", params).fetchone()[0])
        if total == 0:
            return [], 0
        last_offset = ((total - 1) // limit) * limit
        rows = self.db.execute(page_sql, (*params, limit, last_offset)).fetchall()
        return [str(name) for (name,) in rows], total

    def canonical_active_name(self, name: str) -> str | None:
        """Return the canonical active directory name matching `name` case-insensitively, or None."""
        cleaned = " ".join(name.split())
        if not cleaned:
            return None
        row = self.db.execute(
            "SELECT name FROM customer WHERE active = 1 AND name = ? COLLATE NOCASE LIMIT 1",
            (cleaned,),
        ).fetchone()
        if row is not None:
            return str(row[0])
        if cleaned.isascii():
            return None
        needle = cleaned.casefold()
        rows = self.db.execute("SELECT name FROM customer WHERE active = 1 ORDER BY id ASC").fetchall()
        for (saved,) in rows:
            if str(saved).casefold() == needle:
                return str(saved)
        return None

    def count_customers(self, query: str = "", *, active_only: bool = False) -> int:
        where, params = self._where(query, active_only=active_only)
        return int(self.db.execute(f"SELECT count(*) FROM customer{where}", params).fetchone()[0])

    def customer_matches(self, customer_id: int, query: str = "", *, active_only: bool = False) -> bool:
        where, params = self._where(query, active_only=active_only)
        predicate = where.removeprefix(" WHERE ")
        sql = (
            f"SELECT 1 FROM customer WHERE id = ? AND {predicate} LIMIT 1"
            if predicate
            else "SELECT 1 FROM customer WHERE id = ? LIMIT 1"
        )
        return self.db.execute(sql, [customer_id, *params]).fetchone() is not None

    def customer_position(self, customer_id: int, query: str = "", *, active_only: bool = False) -> int | None:
        where, params = self._where(query, active_only=active_only)
        predicate = where.removeprefix(" WHERE ")
        match_sql = (
            f"SELECT name FROM customer WHERE id = ? AND {predicate}"
            if predicate
            else "SELECT name FROM customer WHERE id = ?"
        )
        target = self.db.execute(match_sql, [customer_id, *params]).fetchone()
        if target is None:
            return None
        before_sql = (
            f"SELECT count(*) FROM customer WHERE {predicate} AND name COLLATE NOCASE < ?"
            if predicate
            else "SELECT count(*) FROM customer WHERE name COLLATE NOCASE < ?"
        )
        return int(self.db.execute(before_sql, [*params, target[0]]).fetchone()[0])

    def list_customers(
        self,
        query: str = "",
        *,
        active_only: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[Customer]:
        where, params = self._where(query, active_only=active_only)
        sql = (
            f"SELECT id, name, phone, email, note, active, created_at FROM customer{where} ORDER BY name COLLATE NOCASE"
        )
        if limit is not None:
            sql += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        rows = self.db.execute(sql, params).fetchall()
        return [_customer(row) for row in rows]

    def get(self, customer_id: int) -> Customer | None:
        row = self.db.execute(
            "SELECT id, name, phone, email, note, active, created_at FROM customer WHERE id = ?",
            (customer_id,),
        ).fetchone()
        return _customer(row) if row else None

    def find_by_name(self, name: str) -> Customer | None:
        cleaned = " ".join(name.split())
        if not cleaned:
            return None
        row = self.db.execute(
            "SELECT id, name, phone, email, note, active, created_at FROM customer WHERE name = ? COLLATE NOCASE",
            (cleaned,),
        ).fetchone()
        return _customer(row) if row else None

    def create(self, name: str, phone: str = "", email: str = "", note: str = "") -> Customer:
        clean_name = tidy_customer_name(name)
        clean_phone = tidy_phone(phone)
        clean_email = tidy_email(email)
        clean_note = tidy_customer_note(note)
        with transaction(self.db):
            existing = self.find_by_name(clean_name)
            if existing is not None:
                raise ValueError(f"There is already a customer called {existing.name}.")
            created_at = self.store.clock()
            customer_id = int(
                self.db.execute(
                    "INSERT INTO customer (name, phone, email, note, active, created_at) VALUES (?, ?, ?, ?, 1, ?)",
                    (clean_name, clean_phone, clean_email, clean_note, created_at),
                ).lastrowid
            )
        return Customer(customer_id, clean_name, clean_phone, clean_email, clean_note, True, created_at)

    def ensure(self, name: str) -> Customer:
        """Return an existing customer matching `name` (case-insensitively), or create an active one."""
        return self.ensure_invoice_customer(tidy_customer_name(name))

    def ensure_invoice_customer(self, name: str) -> Customer:
        """Keep older pending invoices valid even when their stored name exceeds the editor limit."""
        clean_name = " ".join(name.split())
        if not clean_name:
            raise ValueError("A customer name is required.")
        with transaction(self.db):
            existing = self.find_by_name(clean_name)
            if existing is not None:
                return existing
            created_at = self.store.clock()
            customer_id = int(
                self.db.execute(
                    "INSERT INTO customer (name, phone, email, note, active, created_at) VALUES (?, '', '', '', 1, ?)",
                    (clean_name, created_at),
                ).lastrowid
            )
        return Customer(customer_id, clean_name, "", "", "", True, created_at)

    def update(
        self,
        customer_id: int,
        *,
        name: object = _UNSET,
        phone: object = _UNSET,
        email: object = _UNSET,
        note: object = _UNSET,
        active: object = _UNSET,
    ) -> Customer:
        with transaction(self.db):
            current = self.get(customer_id)
            if current is None:
                raise ValueError("There is no such customer.")
            new_name = current.name if name is _UNSET else tidy_customer_name(str(name))
            new_phone = current.phone if phone is _UNSET else tidy_phone(str(phone))
            new_email = current.email if email is _UNSET else tidy_email(str(email))
            new_note = current.note if note is _UNSET else tidy_customer_note(str(note))
            new_active = current.active if active is _UNSET else bool(active)
            if new_name.casefold() != current.name.casefold():
                clash = self.find_by_name(new_name)
                if clash is not None and clash.id != customer_id:
                    raise ValueError(f"There is already a customer called {clash.name}.")
            self.db.execute(
                "UPDATE customer SET name = ?, phone = ?, email = ?, note = ?, active = ? WHERE id = ?",
                (new_name, new_phone, new_email, new_note, int(new_active), customer_id),
            )
        return Customer(customer_id, new_name, new_phone, new_email, new_note, new_active, current.created_at)

    def summary(self, customer_id: int) -> CustomerSummary:
        """Aggregate sale count, net lifetime spend, unpaid invoices, and refund count for `customer_id`."""
        sale_count, gross_spend = self.db.execute(
            "SELECT count(*), coalesce(sum(total), 0) FROM sale WHERE customer_id = ?",
            (customer_id,),
        ).fetchone()
        refund_count, refunded_value = self.db.execute(
            "SELECT count(DISTINCT r.id), coalesce(sum(rl.amount), 0)"
            " FROM refund r"
            " JOIN sale s ON s.id = r.sale_id"
            " LEFT JOIN refund_line rl ON rl.refund_id = r.id"
            " WHERE s.customer_id = ?",
            (customer_id,),
        ).fetchone()
        unpaid_invoices = self.db.execute(
            f"SELECT count(*) FROM ("
            f"  SELECT v.amount, {_returned('v.sale_id')} AS returned, {_settled('v.sale_id')} AS settled"
            f"  FROM invoice v"
            f"  WHERE v.customer_id = ?"
            f"  UNION ALL"
            f"  SELECT v.amount, {_returned('v.sale_id')} AS returned, {_settled('v.sale_id')} AS settled"
            f"  FROM sale s"
            f"  JOIN invoice v ON v.sale_id = s.id"
            f"  WHERE s.customer_id = ? AND v.customer_id IS NULL"
            f") WHERE {OWED}",
            (customer_id, customer_id),
        ).fetchone()[0]
        return CustomerSummary(
            sale_count=int(sale_count),
            lifetime_spend=max(0, int(gross_spend) - int(refunded_value)),
            unpaid_invoices=int(unpaid_invoices),
            refund_count=int(refund_count),
        )

    def history_count(self, customer_id: int) -> int:
        return int(self.db.execute("SELECT count(*) FROM sale WHERE customer_id = ?", (customer_id,)).fetchone()[0])

    def history(self, customer_id: int, limit: int, offset: int = 0) -> list[CustomerPurchase]:
        """Unified sales, invoices, and refunds for `customer_id`, newest first."""
        rows = self.db.execute(
            f"SELECT s.id, s.at, s.clerk, s.total,"
            f"  (SELECT count(*) FROM refund r WHERE r.sale_id = s.id) AS refund_count,"
            f"  v.amount AS inv_amount,"
            f"  CASE WHEN v.sale_id IS NOT NULL THEN {_returned('v.sale_id')} ELSE 0 END AS inv_returned,"
            f"  CASE WHEN v.sale_id IS NOT NULL THEN {_settled('v.sale_id')} ELSE 0 END AS inv_settled"
            f" FROM sale s"
            f" LEFT JOIN invoice v ON v.sale_id = s.id"
            f" WHERE s.customer_id = ?"
            f" ORDER BY s.id DESC LIMIT ? OFFSET ?",
            (customer_id, limit, offset),
        ).fetchall()
        purchases: list[CustomerPurchase] = []
        for sale_id, at, clerk, total, refund_count, inv_amount, inv_returned, inv_settled in rows:
            method_rows = self.db.execute(
                "SELECT DISTINCT method FROM standing_payment WHERE sale_id = ? ORDER BY position",
                (sale_id,),
            ).fetchall()
            methods = tuple(str(m[0]) for m in method_rows)
            inv_state = ""
            if inv_amount is not None:
                if int(inv_amount) > int(inv_returned) + int(inv_settled):
                    inv_state = "Part paid" if inv_settled else "Unpaid"
                else:
                    inv_state = "Paid" if inv_settled else "Returned"
            purchases.append(
                CustomerPurchase(
                    sale_id=int(sale_id),
                    at=str(at),
                    clerk=str(clerk),
                    total=int(total),
                    methods=methods,
                    invoice_state=inv_state,
                    refund_count=int(refund_count),
                )
            )
        return purchases


def _customer(row: tuple[object, ...]) -> Customer:
    return Customer(
        id=int(row[0]),  # type: ignore[call-overload]
        name=str(row[1]),
        phone=str(row[2]),
        email=str(row[3]),
        note=str(row[4]),
        active=bool(row[5]),
        created_at=str(row[6]),
    )

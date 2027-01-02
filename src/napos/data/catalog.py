"""Persist products, catalogue audit decisions, stock counts, and stock movements."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from ..domain.sale import DeliveryLine, Product, StockMovement, part_of_a_piece
from .database import Connection, transaction


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _marks(eligible: Iterable[str]) -> str:
    """The methods for marked products that may pay for something, as they are saved."""
    return ",".join(sorted(eligible))


def _marked(text: str) -> frozenset[str]:
    return frozenset(filter(None, text.split(",")))


@dataclass(frozen=True)
class CatalogDecision:
    proposal_id: str
    epoch: str
    kind: str
    product_key: str


def _audit_product(
    name: str,
    price: int,
    category: str,
    weighed: int,
    unit: str,
    hidden: int,
    has_picture: int,
    cost: int | None,
    pack_name: str,
    pack_size: int,
    pack_price: int,
    decimals: int,
    tax: str,
    supplier: str,
) -> str:
    return json.dumps(
        {
            "name": name,
            "price_cents": price,
            "category": category,
            "weighed": bool(weighed),
            "unit": unit,
            "hidden": bool(hidden),
            "has_picture": bool(has_picture),
            "cost_cents": cost,
            "pack_name": pack_name,
            "pack_size": pack_size,
            "pack_price_cents": pack_price,
            "decimals": bool(decimals),
            "tax": tax,
            "supplier": supplier,
        }
    )


class CatalogStore:
    """Persistence for products, catalogue audit decisions, stock counts, and stock movements."""

    def __init__(self, connection: Connection, clock: Callable[[], str] = _now) -> None:
        self.db = connection
        self.clock = clock

    def put_product(self, product: Product, *, actor: str = "", proposal: CatalogDecision | None = None) -> None:
        """Add or change a product, with any audit entry in the same transaction."""
        with transaction(self.db):
            self._put_product(product, actor=actor, proposal=proposal)

    def bulk_update_products(self, products: Iterable[Product], *, actor: str = "") -> int:
        """Update multiple products atomically in one transaction, with optional audit rows."""
        batch = list(products)
        if not batch:
            return 0
        with transaction(self.db):
            for product in batch:
                self._put_product(product, actor=actor)
        return len(batch)

    def _put_product(self, product: Product, *, actor: str = "", proposal: CatalogDecision | None = None) -> None:
        before = None
        if actor:
            before = self.db.execute(
                "SELECT name, price, category, weighed, unit, hidden, length(picture) > 0, cost, pack_name, pack_size,"
                " pack_price, decimals, tax, supplier FROM product WHERE key = ?",
                (product.key,),
            ).fetchone()
        was_counted = self._counted(product.key)
        known = "SELECT 1 FROM tax_rate WHERE key = ?"
        if product.tax not in ("", "none") and not self.db.execute(known, (product.tax,)).fetchone():
            raise ValueError(f"there is no tax rate called {product.tax!r}")
        self.db.execute(
            "INSERT INTO product (key, name, price, category, weighed, unit, counted, eligible, tax, hidden, tare,"
            " barcode, code, picture, favourite, favourite_order, group_name, size_label, supplier,"
            " low_stock_threshold, cost, pack_name, pack_size, pack_price, decimals)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET"
            " name = excluded.name,"
            " price = excluded.price, category = excluded.category, weighed = excluded.weighed,"
            " unit = excluded.unit, counted = excluded.counted, eligible = excluded.eligible,"
            " tax = excluded.tax, hidden = excluded.hidden, tare = excluded.tare,"
            " barcode = excluded.barcode, code = excluded.code, picture = excluded.picture,"
            " favourite = excluded.favourite, favourite_order = excluded.favourite_order,"
            " group_name = excluded.group_name, size_label = excluded.size_label, supplier = excluded.supplier,"
            " low_stock_threshold = excluded.low_stock_threshold, cost = excluded.cost,"
            " pack_name = excluded.pack_name, pack_size = excluded.pack_size, pack_price = excluded.pack_price,"
            " decimals = excluded.decimals",
            (
                product.key,
                product.name,
                product.price,
                product.category,
                product.weighed,
                product.unit,
                product.stock is not None,
                _marks(product.eligible),
                product.tax,
                product.hidden,
                product.tare,
                product.barcode,
                product.code,
                product.picture,
                product.favourite,
                product.favourite_order,
                product.group_name,
                product.size_label,
                product.supplier,
                product.low_stock_threshold,
                product.cost,
                product.pack_name,
                product.pack_size,
                product.pack_price,
                product.decimals,
            ),
        )
        # Counting starts, or starts again, from the count given now: sales made
        # while it was off left no movement.
        if product.stock is not None and not was_counted:
            opening = product.stock - self.stock(product.key)
            if opening:
                self._movement(product.key, "corrected", opening, None, "opening count")
        if actor:
            after = _audit_product(
                product.name,
                product.price,
                product.category,
                product.weighed,
                product.unit,
                product.hidden,
                bool(product.picture),
                product.cost,
                product.pack_name,
                product.pack_size,
                product.pack_price,
                product.decimals,
                product.tax,
                product.supplier,
            )
            was = _audit_product(*before) if before else None
            # A save that changes nothing is not an event. A decided proposal always is: its row is what
            # says it was decided.
            if proposal or was != after:
                self._catalog_audit(actor, product.key, proposal, "approved", was, after)

    def reject_product_proposal(self, actor: str, proposal: CatalogDecision) -> None:
        with transaction(self.db):
            self._catalog_audit(actor, proposal.product_key, proposal, "rejected")

    def _catalog_audit(
        self,
        actor: str,
        key: str,
        proposal: CatalogDecision | None,
        decision: str,
        before: str | None = None,
        after: str | None = None,
    ) -> None:
        self.db.execute(
            "INSERT INTO catalog_audit (at, actor, product_key, kind, decision, proposal_id, epoch, before, after)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                self.clock(),
                actor,
                key,
                proposal.kind if proposal else "manual price",
                decision,
                proposal.proposal_id if proposal else None,
                (proposal.epoch or None) if proposal else None,
                before,
                after,
            ),
        )

    def proposal_decided(self, proposal_id: str) -> bool:
        return (
            self.db.execute("SELECT 1 FROM catalog_audit WHERE proposal_id = ?", (proposal_id,)).fetchone() is not None
        )

    def proposal_results(self, epoch: str, limit: int) -> list[dict[str, str]]:
        rows = self.db.execute(
            "SELECT proposal_id, product_key, kind, decision FROM catalog_audit"
            " WHERE epoch = ? ORDER BY id DESC LIMIT ?",
            (epoch, limit),
        )
        return [{"id": id_, "product_key": key, "kind": kind, "status": status} for id_, key, kind, status in rows]

    def import_products(
        self, products: Iterable[Product], counts: Mapping[str, int] | None = None, *, add_only: bool = False
    ) -> tuple[int, int]:
        """Add or change these products, all or none, and say how many were added and changed.

        `counts` is what the file gave as the stock of products already counted.
        Each one is recorded as a correction, and no other product's stock moves.
        """
        batch = list(products)
        with transaction(self.db):
            known = {key for (key,) in self.db.execute("SELECT key FROM product")}
            updated = [product.key for product in batch if product.key in known]
            if updated and add_only:
                raise ValueError(f"product key {updated[0]!r} already exists")
            for key in updated:  # cleared first, so two products can swap barcodes
                self.db.execute("UPDATE product SET barcode = '', code = '' WHERE key = ?", (key,))
            for product in batch:
                self.put_product(product)
            for key, counted in (counts or {}).items():
                self.correct_stock(key, counted, "CSV import")
        return len(batch) - len(updated), len(updated)

    def products(self, keys: Iterable[str] | None = None) -> list[Product]:
        params: tuple[str, ...] = ()
        where = ""
        if keys is not None:
            wanted = tuple(dict.fromkeys(keys))
            if not wanted:
                return []
            where = f" WHERE p.key IN ({', '.join('?' for _ in wanted)})"
            params = wanted
        rows = self.db.execute(
            "SELECT p.key, p.name, p.price, p.category, p.weighed, p.unit, p.counted, p.eligible, p.tax, p.hidden,"
            " p.tare, p.barcode, p.code, p.picture, p.favourite, p.favourite_order, p.group_name, p.size_label,"
            " p.supplier, p.low_stock_threshold, p.cost, p.pack_name, p.pack_size, p.pack_price, p.decimals,"
            " CASE WHEN p.counted"
            " THEN (SELECT coalesce(sum(quantity), 0) FROM stock_movement m WHERE m.product_key = p.key)"
            " ELSE NULL END"
            f" FROM product p{where} ORDER BY p.rowid",
            params,
        ).fetchall()
        return [
            Product(
                key,
                name,
                price,
                category,
                bool(weighed),
                unit,
                count if counted else None,
                _marked(eligible),
                tax,
                bool(hidden),
                int(tare),
                barcode,
                code,
                picture,
                bool(favourite),
                int(favourite_order),
                group_name,
                size_label,
                supplier,
                None if low_stock_threshold is None else int(low_stock_threshold),
                cost,
                pack_name,
                int(pack_size),
                int(pack_price),
                bool(decimals),
            )
            for (
                key,
                name,
                price,
                category,
                weighed,
                unit,
                counted,
                eligible,
                tax,
                hidden,
                tare,
                barcode,
                code,
                picture,
                favourite,
                favourite_order,
                group_name,
                size_label,
                supplier,
                low_stock_threshold,
                cost,
                pack_name,
                pack_size,
                pack_price,
                decimals,
                count,
            ) in rows
        ]

    def stock(self, key: str) -> int:
        row = self.db.execute("SELECT coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ?", (key,))
        return int(row.fetchone()[0])

    def stock_history(self, key: str, *, limit: int = 50, offset: int = 0) -> tuple[list[StockMovement], int]:
        """Paged stock movements for a product, newest first, with running balances matching `stock(key)`."""
        if limit < 0 or offset < 0:
            raise ValueError("limit and offset must not be negative")
        count_row = self.db.execute(
            "SELECT count(*), coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ?",
            (key,),
        ).fetchone()
        total = int(count_row[0])
        if not total or limit == 0 or offset >= total:
            return [], total
        rows = self.db.execute(
            "SELECT id, product_key, at, kind, quantity, sale_id, note"
            " FROM stock_movement WHERE product_key = ?"
            " ORDER BY id DESC LIMIT ? OFFSET ?",
            (key, limit, offset),
        ).fetchall()
        if not rows:
            return [], total
        balance = int(count_row[1])
        if offset > 0:
            first_id = int(rows[0][0])
            newer_sum = int(
                self.db.execute(
                    "SELECT coalesce(sum(quantity), 0) FROM stock_movement WHERE product_key = ? AND id > ?",
                    (key, first_id),
                ).fetchone()[0]
            )
            balance -= newer_sum
        movements: list[StockMovement] = []
        for movement_id, product_key, at, kind, quantity, sale_id, note in rows:
            qty = int(quantity)
            movements.append(
                StockMovement(
                    int(movement_id),
                    product_key,
                    at,
                    kind,
                    qty,
                    balance,
                    None if sale_id is None else int(sale_id),
                    note,
                )
            )
            balance -= qty
        return movements, total

    def _check_quantity(self, key: str, quantity: int) -> None:
        row = self.db.execute("SELECT weighed, decimals FROM product WHERE key = ?", (key,)).fetchone()
        if row and part_of_a_piece(quantity, bool(row[0]), bool(row[1])):
            raise ValueError("The stock quantity is too precise for this product.")

    def move_stock(self, key: str, kind: str, quantity: int, note: str = "") -> None:
        """Record stock received or thrown out, or a correction."""
        if kind not in ("received", "corrected", "thrown out"):
            raise ValueError(kind)
        if (kind == "received" and quantity <= 0) or (kind == "thrown out" and quantity >= 0):
            raise ValueError("the sign does not match the kind of movement")
        with transaction(self.db):
            self._check_quantity(key, quantity)
            self._movement(key, kind, quantity, None, note)

    def correct_stock(self, key: str, counted: int, note: str) -> None:
        """Bring a counted product's stock to what was counted on the shelf."""
        cleaned = " ".join(note.split())
        if not cleaned:
            raise ValueError("a stock correction needs a reason")
        with transaction(self.db):
            if not self._counted(key):
                return
            self._check_quantity(key, counted)
            difference = counted - self.stock(key)
            if difference:
                self._movement(key, "corrected", difference, None, cleaned)

    def receive(self, key: str, quantity: int, note: str) -> int:
        """Add what was delivered of a counted product. Returns the movement."""
        if quantity <= 0:
            raise ValueError("received quantity must be above zero")
        with transaction(self.db):
            if not self._counted(key):
                raise ValueError("the stock of that product is not counted")
            self._check_quantity(key, quantity)
            return self._movement(key, "received", quantity, None, note)

    def receive_batch(self, lines: Sequence[DeliveryLine], note: str = "", *, actor: str = "") -> list[int]:
        """Receive multiple counted products and apply any unit-cost updates atomically.

        Inserts one `received` row in `stock_movement` per line with `note` (typically the supplier name)
        and updates `product.cost` for any line whose cost changed. When `actor` is provided, each unit-cost
        change is also recorded in `catalog_audit` in the same transaction. Returns the inserted movement IDs.
        If any line fails validation or database write, zero movements, cost changes, and audit rows commit.
        """
        batch = list(lines)
        if not batch:
            raise ValueError("delivery batch has no items")
        cleaned_note = " ".join(note.split())
        movement_ids: list[int] = []
        with transaction(self.db):
            for line in batch:
                if type(line.quantity) is not int or line.quantity <= 0:
                    raise ValueError("received quantity must be above zero")
                row = self.db.execute(
                    "SELECT counted, weighed, decimals, cost FROM product WHERE key = ?",
                    (line.key,),
                ).fetchone()
                if not row or not row[0]:
                    raise ValueError("the stock of that product is not counted")
                if part_of_a_piece(line.quantity, bool(row[1]), bool(row[2])):
                    raise ValueError("The stock quantity is too precise for this product.")
                if line.cost is not None and (type(line.cost) is not int or line.cost < 0):
                    raise ValueError("unit cost cannot be negative")
                movement_ids.append(self._movement(line.key, "received", line.quantity, None, cleaned_note))
                if line.cost is not None and line.cost != row[3]:
                    before = None
                    if actor:
                        before = self.db.execute(
                            "SELECT name, price, category, weighed, unit, hidden, length(picture) > 0, cost, pack_name,"
                            " pack_size, pack_price, decimals, tax, supplier FROM product WHERE key = ?",
                            (line.key,),
                        ).fetchone()
                    self.db.execute("UPDATE product SET cost = ? WHERE key = ?", (line.cost, line.key))
                    if actor and before is not None:
                        (
                            name,
                            price,
                            category,
                            weighed,
                            unit,
                            hidden,
                            has_picture,
                            old_cost,
                            pack_name,
                            pack_size,
                            pack_price,
                            decimals,
                            tax,
                            supplier,
                        ) = before
                        was = _audit_product(
                            name,
                            price,
                            category,
                            weighed,
                            unit,
                            hidden,
                            has_picture,
                            old_cost,
                            pack_name,
                            pack_size,
                            pack_price,
                            decimals,
                            tax,
                            supplier,
                        )
                        after = _audit_product(
                            name,
                            price,
                            category,
                            weighed,
                            unit,
                            hidden,
                            has_picture,
                            line.cost,
                            pack_name,
                            pack_size,
                            pack_price,
                            decimals,
                            tax,
                            supplier,
                        )
                        self._catalog_audit(actor, line.key, None, "approved", was, after)
        return movement_ids

    def _movement(self, key: str, kind: str, quantity: int, sale_id: int | None, note: str = "") -> int:
        added = self.db.execute(
            "INSERT INTO stock_movement (product_key, at, kind, quantity, sale_id, note) VALUES (?, ?, ?, ?, ?, ?)",
            (key, self.clock(), kind, quantity, sale_id, note),
        )
        return int(added.lastrowid)

    def _counted(self, key: str) -> bool:
        row = self.db.execute("SELECT counted FROM product WHERE key = ?", (key,)).fetchone()
        return bool(row and row[0])

    def _moves(self, key: str, weighed: bool, unit: str) -> bool:
        """Whether goods sold that way move this product's count.

        They do not once it is sold another way: half a kilogram is not half a piece.
        """
        row = self.db.execute("SELECT counted, weighed, unit FROM product WHERE key = ?", (key,)).fetchone()
        return bool(row and row[0] and bool(row[1]) == weighed and (not weighed or row[2] == unit))

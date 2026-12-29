"""Persist automatic promotion rules in SQLite."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from ..domain.promotions import Promotion
from .database import Connection, transaction


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _encode_days(days: tuple[int, ...]) -> str:
    return ",".join(str(day) for day in sorted(set(days)))


def _decode_days(text: str) -> tuple[int, ...]:
    if not text:
        return ()
    return tuple(int(part) for part in text.split(",") if part.strip() != "")


class PromotionStore:
    """CRUD persistence for local automatic promotion rules."""

    def __init__(self, connection: Connection, clock: Callable[[], str] = _now) -> None:
        self.db = connection
        self.clock = clock

    def promotions(self) -> list[Promotion]:
        """All saved promotions in deterministic creation order (lowest id first)."""
        rows = self.db.execute(
            "SELECT id, name, active, rule_type, discount_points, discount_amount,"
            " target_kind, target_value, min_spend, min_qty, buy_qty, get_qty,"
            " reward_kind, reward_value, start_date, end_date, days, start_time, end_time, created_at"
            " FROM promotion ORDER BY id ASC"
        ).fetchall()
        return [
            Promotion(
                id=int(row[0]),
                name=str(row[1]),
                active=bool(row[2]),
                rule_type=str(row[3]),
                discount_points=int(row[4]),
                discount_amount=int(row[5]),
                target_kind=str(row[6]),
                target_value=str(row[7]),
                min_spend=int(row[8]),
                min_qty=int(row[9]),
                buy_qty=int(row[10]),
                get_qty=int(row[11]),
                reward_kind=str(row[12]),
                reward_value=str(row[13]),
                start_date=str(row[14]),
                end_date=str(row[15]),
                days=_decode_days(str(row[16])),
                start_time=str(row[17]),
                end_time=str(row[18]),
                created_at=str(row[19]),
            )
            for row in rows
        ]

    def save_promotion(self, promo: Promotion) -> Promotion:
        """Insert a new promotion or update an existing one by id."""
        clean_name = " ".join(promo.name.split())
        encoded_days = _encode_days(promo.days)
        with transaction(self.db):
            if promo.id > 0:
                changed = self.db.execute(
                    "UPDATE promotion SET name = ?, active = ?, rule_type = ?, discount_points = ?,"
                    " discount_amount = ?, target_kind = ?, target_value = ?, min_spend = ?, min_qty = ?,"
                    " buy_qty = ?, get_qty = ?, reward_kind = ?, reward_value = ?, start_date = ?, end_date = ?,"
                    " days = ?, start_time = ?, end_time = ? WHERE id = ?",
                    (
                        clean_name,
                        int(promo.active),
                        promo.rule_type,
                        promo.discount_points,
                        promo.discount_amount,
                        promo.target_kind,
                        promo.target_value,
                        promo.min_spend,
                        promo.min_qty,
                        promo.buy_qty,
                        promo.get_qty,
                        promo.reward_kind,
                        promo.reward_value,
                        promo.start_date,
                        promo.end_date,
                        encoded_days,
                        promo.start_time,
                        promo.end_time,
                        promo.id,
                    ),
                ).rowcount
                if not changed:
                    raise ValueError("that promotion is no longer there")
                promo_id = promo.id
                created_at = promo.created_at
            else:
                created_at = promo.created_at or self.clock()
                promo_id = int(
                    self.db.execute(
                        "INSERT INTO promotion (name, active, rule_type, discount_points, discount_amount,"
                        " target_kind, target_value, min_spend, min_qty, buy_qty, get_qty,"
                        " reward_kind, reward_value, start_date, end_date, days, start_time, end_time, created_at)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            clean_name,
                            int(promo.active),
                            promo.rule_type,
                            promo.discount_points,
                            promo.discount_amount,
                            promo.target_kind,
                            promo.target_value,
                            promo.min_spend,
                            promo.min_qty,
                            promo.buy_qty,
                            promo.get_qty,
                            promo.reward_kind,
                            promo.reward_value,
                            promo.start_date,
                            promo.end_date,
                            encoded_days,
                            promo.start_time,
                            promo.end_time,
                            created_at,
                        ),
                    ).lastrowid
                )
        return Promotion(
            id=promo_id,
            name=clean_name,
            active=promo.active,
            rule_type=promo.rule_type,
            discount_points=promo.discount_points,
            discount_amount=promo.discount_amount,
            target_kind=promo.target_kind,
            target_value=promo.target_value,
            min_spend=promo.min_spend,
            min_qty=promo.min_qty,
            buy_qty=promo.buy_qty,
            get_qty=promo.get_qty,
            reward_kind=promo.reward_kind,
            reward_value=promo.reward_value,
            start_date=promo.start_date,
            end_date=promo.end_date,
            days=tuple(sorted(set(promo.days))),
            start_time=promo.start_time,
            end_time=promo.end_time,
            created_at=created_at,
        )

    def delete_promotion(self, promo_id: int) -> None:
        """Delete a promotion rule by id."""
        with transaction(self.db):
            self.db.execute("DELETE FROM promotion WHERE id = ?", (promo_id,))

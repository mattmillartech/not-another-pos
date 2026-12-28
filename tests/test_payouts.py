"""Payouts to workers and suppliers: the rules, the ledger and the till's own checks."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from sqlcipher3 import dbapi2 as sqlcipher
from trial import open_past_setup

from napos import demo
from napos.data import database
from napos.data.keys import create_key
from napos.devices import DeviceStatus
from napos.domain.payouts import CASH, MAX_CASH, OTHER, Order, Payee, PayeeKind, Payout, Rate, check_order, period
from napos.services.access import hash_passcode
from napos.services.day_close import DayCloseService
from napos.services.payouts import PayoutDesk, PayoutService
from napos.services.till import SaveFailed, Till, open_demo

HOUR = Order(1, 13500, CASH, rate=1800, unit="hour", quantity=7500)


class Drawer:
    def __init__(self) -> None:
        self.opened = 0

    @property
    def connected(self) -> bool:
        return True

    def status(self) -> DeviceStatus:
        return DeviceStatus("Cash drawer", connected=True, simulated=False)

    def open(self) -> None:
        self.opened += 1


@pytest.fixture
def drawer() -> Drawer:
    return Drawer()


@pytest.fixture
def till(drawer: Drawer) -> Iterator[Till]:
    people = demo.people()
    people[-1].passcode = hash_passcode("1234")
    till = open_demo(demo.PRODUCTS, demo.TAX, demo.METHODS, people, drawer=drawer)
    yield till
    till.close()


@pytest.fixture
def service(till: Till) -> PayoutService:
    service = PayoutService(till, 5)
    staff = service.put_kind(PayeeKind(0, "Staff"))
    supplier = service.put_kind(PayeeKind(0, "Suppliers", brings_stock=True))
    service.put_payee(Payee(0, staff, "Robin"))
    service.put_payee(Payee(0, supplier, "Example Honey"))
    service.put_rate(Rate(0, "hour", 1800))
    return service


def pay(service: PayoutService, order: Order, request: str = "a", code: str = "1234") -> Payout | None:
    return service.pay(request, order, "Alex", code, 0.0)[0]


def reverse(service: PayoutService, number: int, request: str = "undo", code: str = "1234") -> Payout | None:
    return service.reverse(request, number, "Alex", "Wrong amount", code, 0.0)[0]


def cash_paid(till: Till) -> int:
    return till.day_totals().payouts


def test_an_order_is_checked_and_only_cash_is_rounded() -> None:
    odd = Order(1, 12938, CASH, rate=1725, unit="hour", quantity=7500)
    assert check_order(odd, 5) == 12940 and check_order(replace(odd, source=OTHER), 5) == 12938
    assert check_order(HOUR, 1) == 13500
    for bad, problem in (
        (replace(HOUR, amount=13501), "rate times"),
        (replace(HOUR, quantity=0), "above zero"),
        (replace(HOUR, quantity=None), "goes with"),
        (replace(HOUR, unit=""), "unit"),
        (replace(HOUR, source="till"), "way of paying"),
        (Order(1, 0, CASH), "above zero"),
        (Order(1, 12.5, CASH), "above zero"),  # type: ignore[arg-type]
        (Order(1, MAX_CASH + 1, CASH), "most"),
        (Order(1, 2, CASH), "no cash"),
        (Order(1, 500, CASH, received=(("jam", 0),)), "received"),
        (Order(1, 500, CASH, "x" * 81), "too long"),
    ):
        with pytest.raises(ValueError, match=problem):
            check_order(bad, 5)
    assert check_order(Order(1, MAX_CASH + 1, OTHER), 5) == MAX_CASH + 1


def test_periods_are_whole_days_and_go_back() -> None:
    today = date(2026, 3, 1)  # a Sunday
    assert period("day", today, 1).first == date(2026, 2, 28)
    week = period("week", today)
    assert (week.first, week.last) == (date(2026, 2, 23), today) and week.label == "Feb 23 to Mar 1, 2026"
    month = period("month", today, 3)
    assert (month.first, month.last) == (date(2025, 12, 1), date(2025, 12, 31)) and month.label == "December 2025"
    assert week.bounds() == (
        int(datetime(2026, 2, 23).timestamp()),
        int(datetime(2026, 3, 2).timestamp()),
    )
    with pytest.raises(ValueError):
        period("year", today)


def test_a_payout_needs_the_passcode_is_made_once_and_opens_the_drawer_once(
    till: Till, service: PayoutService, drawer: Drawer
) -> None:
    assert pay(service, HOUR, code="0000") is None
    assert (cash_paid(till), drawer.opened) == (0, 0)
    made = pay(service, HOUR)
    assert made and (made.payee, made.kind, made.paid, made.clerk, made.authorised_by) == (
        "Robin", "Staff", 13500, "Alex", "Admin"
    )  # fmt: skip
    assert pay(service, HOUR) == made  # a second tap, or a retry
    assert (cash_paid(till), drawer.opened) == (13500, 1)
    with pytest.raises(SaveFailed, match="something else"):
        pay(service, replace(HOUR, note="other"))
    with pytest.raises(ValueError, match="not a clerk"):
        service.pay("b", HOUR, "Nobody", "1234", 0.0)
    pay(service, Order(1, 777, OTHER), "c")
    assert (cash_paid(till), drawer.opened) == (13500, 1)  # not from the drawer


def test_wrong_passcodes_for_payouts_make_the_admin_wait(service: PayoutService) -> None:
    for _ in range(5):
        pay(service, HOUR, code="0000")
    assert service.pay("a", HOUR, "Alex", "1234", 0.0)[1].wait > 0


def test_a_payout_is_never_changed_and_reversed_once_by_a_linked_entry(
    till: Till, service: PayoutService, drawer: Drawer
) -> None:
    made = pay(service, Order(1, 12938, CASH, "week 1", 1725, "hour", 7500))
    assert made and (made.amount, made.paid, made.rounding) == (12938, 12940, 2)
    assert reverse(service, made.id, code="0000") is None
    undone = reverse(service, made.id)
    assert undone and (undone.reverses, undone.amount, undone.paid, undone.note) == (1, -12938, -12940, "Wrong amount")
    assert reverse(service, made.id) == undone and drawer.opened == 2
    assert cash_paid(till) == 0 and service.book.payout(made.id).reversed_by == undone.id
    with pytest.raises(SaveFailed, match="already reversed"):
        reverse(service, made.id, "again")
    with pytest.raises(SaveFailed, match="cannot be reversed"):
        reverse(service, undone.id, "again")
    with pytest.raises(ValueError, match="reason"):
        service.reverse("x", made.id, "Alex", "  ", "1234", 0.0)

    db = till.store.db
    columns = "request, at, payee_id, payee, kind, unit, amount, paid, source, note, clerk, authorised_by, reverses"
    row = "'{}', 'now', 1, 'Robin', 'Staff', '', {}, {}, 'cash', '', '{}', '{}', {}"
    insert = f"INSERT INTO payout ({columns}) VALUES ({row})"
    pay(service, Order(1, 500, CASH), "b")
    for statement in (
        "UPDATE payout SET paid = 1",
        "DELETE FROM payout",
        insert.replace("INSERT", "INSERT OR REPLACE").format("a", 5, 5, "Alex", "Admin", "NULL"),
        insert.format("n", 5, 5, "Alex", "", "NULL"),  # nobody allowed it
        insert.format("n", 5, 5, "", "Admin", "NULL"),
        insert.format("n", -5, -5, "Alex", "Admin", "NULL"),  # less than nothing, and no reversal
        insert.format("n", -5, -5, "Alex", "Admin", 3),  # undoes only part of it
        insert.format("n", -12938, -12940, "Alex", "Admin", 1),  # reversed before
    ):
        with pytest.raises(sqlcipher.DatabaseError):
            db.execute(statement)
    assert db.execute("SELECT count(*) FROM payout").fetchone()[0] == 3


def test_a_delivery_is_counted_once_and_its_receipt_paid_once(till: Till, service: PayoutService) -> None:
    honey, before = Order(2, 9600, OTHER, received=(("honey", 12000),)), till.products["honey"].stock or 0
    assert pay(service, honey) == pay(service, honey)
    assert till.products["honey"].stock == before + 12000
    row = till.store.db.execute("SELECT kind, quantity, note FROM stock_movement ORDER BY id DESC LIMIT 1").fetchone()
    assert row == ("received", 12000, "Example Honey")
    assert service.book.unpaid_receipts() == []

    till.receive_stock("jam", 6000, "back door")
    (lot,) = service.book.unpaid_receipts()
    assert (lot.product, lot.quantity) == ("Jam", 6000)
    linked = Order(2, 3000, OTHER, receipts=(lot.id,))
    made = pay(service, linked, "b")
    assert made and till.products["jam"].stock == 23000 and service.book.receipts_for(made.id) == [lot]
    with pytest.raises(SaveFailed, match="not paid for"):
        pay(service, linked, "c")
    assert len(service.book.between((0, 2**40), 9)) == 2  # the refused one left nothing behind

    reverse(service, made.id)
    assert till.products["jam"].stock == 23000  # the goods are still here, and can be paid for again
    assert pay(service, linked, "d")
    with pytest.raises(SaveFailed, match="not counted"):
        pay(service, Order(2, 100, OTHER, received=(("coffee", 1000),)), "e")
    for statement in ("UPDATE payout_receipt SET movement_id = 1", "DELETE FROM payout_receipt"):
        with pytest.raises(sqlcipher.DatabaseError):
            till.store.db.execute(statement)


def test_names_and_rates_change_without_touching_past_payouts(service: PayoutService) -> None:
    made = pay(service, HOUR)
    service.put_payee(replace(service.payees[1], name="  Robin   B "))
    service.put_rate(replace(service.rates[1], cents=2000))
    service.put_kind(replace(service.kinds[1], name="Crew"))
    assert made and service.book.payout(made.id) == made
    assert (service.payees[1].name, service.kinds[1].name) == ("Robin B", "Crew")
    again = pay(service, replace(HOUR, rate=2000, amount=15000), "b")
    assert again and (again.payee, again.kind) == ("Robin B", "Crew")
    (total,) = service.book.totals((0, 2**40))  # one person, whatever they were called
    assert (total.payee, total.cash, total.other) == ("Robin B", 28500, 0)
    for add in (
        lambda: service.put_payee(Payee(0, 1, "robin b")),
        lambda: service.put_payee(Payee(0, 9, "Lee")),
        lambda: service.put_payee(Payee(0, 1, " ")),
        lambda: service.put_payee(Payee(0, 1, "x" * 41)),
        lambda: service.put_kind(PayeeKind(0, "CREW")),
        lambda: service.put_rate(Rate(0, "hour", 0)),
        lambda: service.put_rate(Rate(0, "hour", 100, kind_id=9)),
    ):
        with pytest.raises(ValueError):
            add()
    assert service.put_payee(Payee(0, 2, "Robin B"))  # the same name in another kind is somebody else


def test_the_history_goes_by_the_shops_own_days(till: Till, service: PayoutService) -> None:
    noon = datetime(2026, 3, 14, 12).astimezone()
    for number, (when, cents, source) in enumerate(
        [(noon - timedelta(days=1), 1000, CASH), (noon.replace(hour=0), 2000, CASH),
         (noon.replace(hour=23, minute=59, second=59), 3000, OTHER), (noon + timedelta(days=1), 4000, CASH)]
    ):  # fmt: skip
        till.store.clock = when.isoformat
        pay(service, Order(1, cents, source), f"r{number}")
    bounds = period("day", noon.date()).bounds()
    assert [payout.paid for payout in service.book.between(bounds, 9)] == [3000, 2000]
    assert service.book.count(bounds) == 2
    (total,) = service.book.totals(bounds)
    assert (total.cash, total.other, total.paid) == (2000, 3000, 5000)


def test_payouts_belong_to_one_day_and_a_new_one_stops_a_close(till: Till, service: PayoutService) -> None:
    till.record_drawer_event("t", "float_top_up", 20000, "Alex", "Float", "1234", 0.0)
    pay(service, HOUR)
    summary = DayCloseService(till).summary()
    shown = summary.totals
    assert (shown.payouts, shown.last_payout) == (13500, 1)
    pay(service, Order(1, 700, OTHER), "b")
    with pytest.raises(SaveFailed, match="count again"):
        till.close_day("Admin", shown, 6500, 6500)
    till.close_day("Admin", till.day_totals(), 6500, 6500)
    assert till.store.db.execute("SELECT payouts, last_payout, expected FROM day_close").fetchone() == (13500, 2, 6500)
    assert cash_paid(till) == 0
    reverse(service, 1)  # the money comes back a day later, into that day's drawer
    after = DayCloseService(till).summary()
    assert after.totals.payouts == -13500 and after.totals.opening_float == 6500
    assert after.expected - after.totals.opening_float == 13500


def test_a_trial_starts_with_no_payees_and_keeps_what_is_set_up(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    till.keep([replace(till.admins()[0], passcode=hash_passcode("1234"))])
    service = PayoutService(till, 5)
    assert not (service.kinds or service.payees or service.rates)
    service.put_payee(Payee(0, service.put_kind(PayeeKind(0, "Staff")), "Robin"))
    made = pay(service, Order(1, 2500, CASH))
    till.close()
    till, _ = open_past_setup(tmp_path)
    service = PayoutService(till, 5)
    assert service.payees[1].name == "Robin" and made and service.book.payout(made.id) == made
    assert cash_paid(till) == 2500
    till.close()


def test_an_older_till_with_closed_days_gets_payouts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:14])
        db = database.connect(tmp_path / "till.db", create_key(tmp_path / "till.key"))
        db.execute("INSERT INTO setting VALUES ('setup.done', '1')")
        db.execute(
            "INSERT INTO day_close VALUES (1, '2026-01-02T18:00:00+00:00', 'Admin', 0, 0, 0, 0, 0, 0, 900, 0, 0, 0)"
        )
        db.close()
    till, _ = open_past_setup(tmp_path)
    day = till.day_totals()
    assert (day.opening_float, day.payouts, day.last_payout) == (900, 0, 0)
    with pytest.raises(sqlcipher.DatabaseError):
        till.store.db.execute("UPDATE day_close SET payouts = 1")
    till.close()


def test_the_desk_keeps_the_same_payout_until_it_is_done(
    service: PayoutService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A save that may have gone through is tried again under the same number, even after a change of mind."""
    desk = PayoutDesk(service, lambda: date(2026, 3, 14))
    desk.choose_payee(1)
    desk.choose_rate(1)
    desk.typed = "7.5"
    assert desk.review() == "" and desk.question() == "Pay $135.00 to Robin"
    request = desk.request
    monkeypatch.setattr(service.book, "payout", lambda number: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        desk.confirm("Alex", "1234", 0.0)
    monkeypatch.undo()
    assert service.book.count((0, 2**40)) == 0  # nothing half saved
    desk.change()
    assert desk.typed == "7.5" and desk.request == request
    desk.review()
    desk.confirm("Alex", "1234", 0.0)
    assert desk.done and desk.question() == ""
    with pytest.raises(ValueError, match="nothing to record"):
        desk.confirm("Alex", "1234", 0.0)
    desk.finish()
    assert desk.request != request and service.book.count((0, 2**40)) == 1


class _PlanSpy:
    def __init__(self, db: database.Connection) -> None:
        self._db = db
        self.plans: list[tuple[str, list[str]]] = []

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> object:
        if sql.lstrip().upper().startswith("SELECT"):
            rows = self._db.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
            self.plans.append((sql, [row[3] for row in rows]))
        return self._db.execute(sql, params)


def test_payout_and_unpaid_receipt_queries_use_indexes(till: Till, service: PayoutService) -> None:
    pay(service, HOUR)
    till.receive_stock("jam", 6000, "back door")

    spy = _PlanSpy(till.store.db)
    book = service.book
    book.db = spy

    bounds = (0, 2**40)
    book.between(bounds, 50, 0)
    book.count(bounds)
    book.totals(bounds)
    kinds_start = len(spy.plans)
    book.kinds_between(bounds)
    kinds_lines = [line for _, lines in spy.plans[kinds_start:] for line in lines]
    payout_lines = [line for _, lines in spy.plans for line in lines]

    receipt_start = len(spy.plans)
    unpaid = book.unpaid_receipts(100)
    receipt_sql, receipt_lines = spy.plans[receipt_start]

    by_ids_start = len(spy.plans)
    book.unpaid_receipts_by_ids([r.id for r in unpaid])
    by_ids_sql, by_ids_lines = spy.plans[by_ids_start]

    assert len([line for line in payout_lines if "SEARCH " in line and "payout_by_epoch" in line]) == 4, payout_lines
    assert not any(line.startswith("SCAN ") for line in payout_lines), payout_lines
    assert any("SEARCH " in line and "payout_by_epoch" in line for line in kinds_lines), kinds_lines
    assert not any("SCALAR SUBQUERY" in line or "reverses" in line for line in kinds_lines), kinds_lines
    assert "FROM unpaid_receipt u" in receipt_sql
    assert receipt_lines[0] == "SCAN u", receipt_lines
    assert any("SEARCH m USING INTEGER PRIMARY KEY" in line for line in receipt_lines), receipt_lines
    assert not any("TEMP B-TREE FOR ORDER BY" in line or "SCALAR SUBQUERY" in line for line in receipt_lines), (
        receipt_lines
    )
    assert "FROM unpaid_receipt u" in by_ids_sql
    assert any("SEARCH u USING INTEGER PRIMARY KEY" in line for line in by_ids_lines), by_ids_lines
    assert not any(
        line.startswith("SCAN ") or "TEMP B-TREE FOR ORDER BY" in line or "SCALAR SUBQUERY" in line
        for line in by_ids_lines
    ), by_ids_lines


def test_a_renamed_payees_older_payouts_are_still_found(service: PayoutService) -> None:
    pay(service, HOUR)
    service.put_payee(replace(service.payees[1], name="Jo"))
    assert [payout.payee for payout in service.book.between((0, 2**40), 9, payee="Jo")] == ["Robin"]
    assert service.book.count((0, 2**40), payee="Robin") == 1


def test_kinds_between_and_kind_filter_preserve_order_across_renames_reversals_and_empty_periods(
    till: Till, service: PayoutService, monkeypatch: pytest.MonkeyPatch
) -> None:
    noon = datetime(2026, 3, 14, 12).astimezone()
    day_bounds = period("day", noon.date()).bounds()

    # Empty period: no recorded kinds, but next_kind_filter still cycles configured kinds and "".
    assert service.book.kinds_between(day_bounds) == []
    desk = PayoutDesk(service, lambda: noon.date())
    desk.choose_tab("history")
    empty_cycle: list[str] = []
    for _ in range(3):
        desk.next_kind_filter()
        empty_cycle.append(desk.kind_filter)
    assert empty_cycle == ["Staff", "Suppliers", ""]

    # Out-of-period payout with a distinct historical kind should not appear in today's kinds.
    till.store.clock = (noon - timedelta(days=1)).isoformat
    service.put_kind(replace(service.kinds[1], name="YesterdayOnly"))
    pay(service, Order(1, 500, CASH), "prev")

    # Today's payouts: renamed historical kinds and a reversed payout.
    till.store.clock = noon.isoformat
    service.put_kind(replace(service.kinds[1], name="Staff"))
    pay(service, Order(1, 1000, CASH), "p1")  # Staff

    service.put_kind(replace(service.kinds[1], name="Crew"))
    sup = pay(service, Order(2, 2000, OTHER), "p2")  # Suppliers
    assert sup is not None
    reverse(service, sup.id, "p2-undo")  # Reversed Suppliers payout

    pay(service, Order(1, 1500, CASH), "p3")  # Crew
    service.put_kind(replace(service.kinds[1], name="Team"))
    service.put_kind(replace(service.kinds[2], name="Growers"))
    pay(service, Order(2, 2500, OTHER), "p4")  # Growers
    pay(service, Order(2, 500, OTHER), "p5")  # Duplicate Growers

    assert service.book.kinds_between(day_bounds) == ["Staff", "Suppliers", "Crew", "Growers"]

    # Cycling kind filters must not call all_between() and must keep configured kinds first,
    # followed by historical kinds in first-appearance order, then wrap back to "".
    monkeypatch.setattr(
        service.book, "all_between", lambda *a, **kw: pytest.fail("next_kind_filter should not call all_between")
    )
    cycle: list[str] = []
    for _ in range(6):
        desk.next_kind_filter()
        cycle.append(desk.kind_filter)
    assert cycle == ["Team", "Growers", "Staff", "Suppliers", "Crew", ""]


def test_unpaid_receipt_table_tracks_receive_pay_reversal_and_product_edits(till: Till, service: PayoutService) -> None:
    db = till.store.db

    def tracked_ids() -> list[int]:
        return [row[0] for row in db.execute("SELECT movement_id FROM unpaid_receipt ORDER BY movement_id").fetchall()]

    # Non-received stock movements must not enter unpaid_receipt.
    till.correct_stock("jam", 1000, "recount")
    assert tracked_ids() == []

    # Receiving and paying in a single PayoutStore.save() transaction cancels out cleanly.
    instant = pay(service, Order(2, 4800, OTHER, received=(("honey", 6000),)), "instant")
    assert instant is not None
    assert tracked_ids() == []
    assert service.book.unpaid_receipts() == []

    # Receiving stock inserts into unpaid_receipt; paying removes it; reversing restores it; re-paying removes it.
    first_id = till.store.receive("jam", 6000, "morning")
    second_id = till.store.receive("honey", 4000, "afternoon")
    assert tracked_ids() == [first_id, second_id]
    assert [r.id for r in service.book.unpaid_receipts()] == [second_id, first_id]

    # Product rename and unit edit appear immediately because product is joined at read time.
    renamed = replace(till.products["jam"], name="Berry Jam", unit="jar")
    till.put_product(renamed)
    assert [(r.id, r.product, r.unit) for r in service.book.unpaid_receipts_by_ids([first_id])] == [
        (first_id, "Berry Jam", "jar")
    ]

    paid_first = pay(service, Order(2, 3000, OTHER, receipts=(first_id,)), "pay-first")
    assert paid_first is not None
    assert tracked_ids() == [second_id]
    assert [r.id for r in service.book.unpaid_receipts()] == [second_id]

    assert reverse(service, paid_first.id, "undo-first") is not None
    assert tracked_ids() == [first_id, second_id]
    assert [r.id for r in service.book.unpaid_receipts()] == [second_id, first_id]

    assert pay(service, Order(2, 3000, OTHER, receipts=(first_id,)), "repay-first") is not None
    assert tracked_ids() == [second_id]
    assert [r.id for r in service.book.unpaid_receipts()] == [second_id]


def test_unpaid_receipts_by_ids_filters_orders_and_skips_empty(till: Till, service: PayoutService) -> None:
    r1 = till.store.receive("jam", 1000, "one")
    r2 = till.store.receive("honey", 2000, "two")
    r3 = till.store.receive("jam", 3000, "three")
    assert pay(service, Order(2, 1000, OTHER, receipts=(r2,)), "pay-r2") is not None

    spy = _PlanSpy(till.store.db)
    book = service.book
    book.db = spy

    assert book.unpaid_receipts_by_ids([]) == []
    assert book.unpaid_receipts_by_ids(set()) == []
    assert spy.plans == []

    found = book.unpaid_receipts_by_ids([r1, r2, r3, r1, 999999])
    assert [r.id for r in found] == [r3, r1]
    assert len(spy.plans) == 1


def test_migration_42_backfills_unpaid_receipt_and_passes_integrity_checks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = create_key(tmp_path / "till.key")
    db_path = tmp_path / "till.db"
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:41])
        db = database.connect(db_path, key)
        db.execute("INSERT INTO product (key, name, price, category, counted) VALUES ('jam', 'Jam', 500, 'Pantry', 1)")
        db.execute("INSERT INTO payee_kind VALUES (1, 'Suppliers', 1, 1)")
        db.execute("INSERT INTO payee VALUES (1, 1, 'Example Honey', 1)")
        # 1: unpaid received; 2: paid received; 3: reversed-only received; 4: reversed then re-paid; 5: non-received
        db.execute(
            "INSERT INTO stock_movement VALUES (1, 'jam', '2026-03-11T09:00:00+00:00', 'received', 1000, NULL, 'unpaid')"
        )
        db.execute(
            "INSERT INTO stock_movement VALUES (2, 'jam', '2026-03-11T10:00:00+00:00', 'received', 2000, NULL, 'paid')"
        )
        db.execute(
            "INSERT INTO stock_movement VALUES (3, 'jam', '2026-03-11T11:00:00+00:00', 'received', 3000, NULL, 'reversed')"
        )
        db.execute(
            "INSERT INTO stock_movement VALUES (4, 'jam', '2026-03-11T12:00:00+00:00', 'received', 4000, NULL, 'repaid')"
        )
        db.execute(
            "INSERT INTO stock_movement VALUES (5, 'jam', '2026-03-11T13:00:00+00:00', 'corrected', -500, NULL, 'adj')"
        )
        # Standing payout for movement 2
        db.execute(
            "INSERT INTO payout VALUES (1, 'p1', '2026-03-11T10:05:00+00:00', 1, 'Example Honey', 'Suppliers',"
            " NULL, '', NULL, 1000, 1000, 'other', '', 'Alex', 'Admin', NULL)"
        )
        db.execute("INSERT INTO payout_receipt VALUES (1, 2)")
        # Reversed payout for movements 3 and 4
        db.execute(
            "INSERT INTO payout VALUES (2, 'p2', '2026-03-11T11:05:00+00:00', 1, 'Example Honey', 'Suppliers',"
            " NULL, '', NULL, 2000, 2000, 'other', '', 'Alex', 'Admin', NULL)"
        )
        db.execute("INSERT INTO payout_receipt VALUES (2, 3)")
        db.execute("INSERT INTO payout_receipt VALUES (2, 4)")
        db.execute(
            "INSERT INTO payout VALUES (3, 'p2-rev', '2026-03-11T11:10:00+00:00', 1, 'Example Honey', 'Suppliers',"
            " NULL, '', NULL, -2000, -2000, 'other', 'Wrong', 'Alex', 'Admin', 2)"
        )
        # Standing re-payout for movement 4 only
        db.execute(
            "INSERT INTO payout VALUES (4, 'p3', '2026-03-11T12:05:00+00:00', 1, 'Example Honey', 'Suppliers',"
            " NULL, '', NULL, 1500, 1500, 'other', '', 'Alex', 'Admin', NULL)"
        )
        db.execute("INSERT INTO payout_receipt VALUES (4, 4)")
        db.close()

    upgraded = database.connect(db_path, key)
    try:
        assert upgraded.execute("PRAGMA user_version").fetchone()[0] == len(database.MIGRATIONS)
        backfilled = [
            row[0] for row in upgraded.execute("SELECT movement_id FROM unpaid_receipt ORDER BY movement_id").fetchall()
        ]
        assert backfilled == [1, 3]

        copy_path = tmp_path / "copy.db"
        database.backup(upgraded, copy_path, key)
        copy = database.connect(copy_path, key)
        try:
            assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert copy.execute("PRAGMA foreign_key_check").fetchall() == []
            assert [
                row[0] for row in copy.execute("SELECT movement_id FROM unpaid_receipt ORDER BY movement_id").fetchall()
            ] == [1, 3]
        finally:
            copy.close()
    finally:
        upgraded.close()


def test_payout_desk_stock_lines_skips_empty_queries_and_uses_id_lookup(
    till: Till, service: PayoutService, monkeypatch: pytest.MonkeyPatch
) -> None:
    r1 = till.store.receive("jam", 2000, "first")
    r2 = till.store.receive("honey", 3000, "second")

    desk = PayoutDesk(service, lambda: date(2026, 3, 14))
    desk.choose_payee(2)
    desk.choose_rate(0)
    desk.typed = "50"
    assert desk.review() == ""

    # When self.receipts is empty, review view must not query unpaid_receipts() or unpaid_receipts_by_ids().
    monkeypatch.setattr(
        service.book, "unpaid_receipts", lambda *a, **kw: pytest.fail("_stock_lines should not call unpaid_receipts")
    )
    monkeypatch.setattr(
        service.book,
        "unpaid_receipts_by_ids",
        lambda *a, **kw: pytest.fail("_stock_lines should not call unpaid_receipts_by_ids when receipts is empty"),
    )
    assert desk.view()["lines"] == []

    # When self.receipts is non-empty, review view must call unpaid_receipts_by_ids() (not unpaid_receipts()).
    monkeypatch.undo()
    monkeypatch.setattr(
        service.book, "unpaid_receipts", lambda *a, **kw: pytest.fail("_stock_lines should not call unpaid_receipts")
    )
    desk.change()
    desk.received["jam"] = 1000
    desk.receipts = {r1, r2}
    assert desk.review() == ""
    assert desk.view()["lines"] == [
        "Receive now: 1 \u00d7 Jam",
        "Already received: 3 \u00d7 Honey jar",
        "Already received: 2 \u00d7 Jam",
    ]

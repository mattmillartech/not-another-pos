"""Sales, voucher and payout reports: what they add up to, and that it is what the day close counted."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from random import Random
from typing import overload

import pytest
from trial import open_past_setup

from napos import demo
from napos.data import database
from napos.data.invoices import InvoiceStore
from napos.data.keys import create_key
from napos.data.reports import Reach, ReportStore
from napos.data.store import Handover, Store
from napos.domain.discount import Discount
from napos.domain.invoices import WAYS
from napos.domain.methods import OtherMethod
from napos.domain.payouts import CASH, OTHER, Order, Payee, PayeeKind, Payout, Rate
from napos.domain.refunds import RefundBlocked
from napos.domain.reports import (
    COLUMNS,
    DEFAULT_COLUMNS,
    GROUPS,
    SALES,
    Layout,
    Payments,
    Table,
    Way,
    dates,
    export_csv,
    payout_table,
    quantities_text,
    returned,
    sales_table,
    shown,
    sold,
    step_month,
)
from napos.domain.sale import Sale
from napos.domain.tax import TaxSettings
from napos.services.access import hash_passcode
from napos.services.invoices import InvoiceService
from napos.services.payouts import PayoutService
from napos.services.reports import ReportDesk
from napos.services.till import SaveFailed, Till, open_demo
from napos.ui.importing import write_report_file

NOON = datetime(2026, 3, 11, 12, 0)  # a Wednesday, by this computer's clock


class Clock:
    def __init__(self) -> None:
        self.at = NOON

    def __call__(self) -> str:
        return self.at.astimezone(UTC).isoformat(timespec="seconds")


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def till(clock: Clock) -> Iterator[Till]:
    people = demo.people()
    people[-1].passcode = hash_passcode("1234")
    till = open_demo(demo.PRODUCTS, demo.TAX, demo.METHODS, people)
    till.store.clock = clock
    yield till
    till.close()


@pytest.fixture
def desk(till: Till, clock: Clock) -> ReportDesk:
    return ReportDesk(till, lambda: clock.at, till.method_name)


def ring(till: Till, name: str, sale: Sale, clerk: str = "Alex") -> int:
    return till.complete(name, clerk, sale)


def new_sale(till: Till, *keys: str, step: int = 5) -> Sale:
    sale = Sale(cash_step=step, tax=till.tax, methods=till.methods)
    for key in keys:
        sale.add(till.products[key])
    return sale


def pay_with(sale: Sale, method: str, amount: int) -> None:
    if method == "Invoice":
        sale.pay_invoice(amount, "Maple Hall")
    else:
        sale.pay_exact(method, amount)


def give_back(
    till: Till, request: str, number: int, back: list[int], cash_instead: bool = False, way: int = 0
) -> Handover:
    quote = till.quotes(number, back, cash_instead)[way]
    return till.refund(request, number, "Riley", "Changed their mind", quote, frozenset(), cash_instead)


def made(desk: ReportDesk, group: str, period: str = "close", back: int = 0, only: str = "") -> Table:
    desk.change()
    desk.choose_report(next(report for report, groups in GROUPS.items() if group in groups))
    desk.choose_group(group)
    if only:
        desk.columns = set(only.split())
    desk.choose_period(period)
    desk.look_back(back)
    desk.show()
    assert desk.table
    return desk.table


def column(table: Table, title: str) -> int:
    return [c.title for c in table.columns].index(title)


def by_name(table: Table, title: str) -> dict:
    return {row[0]: row[column(table, title)] for row in table.rows}


def test_a_line_splits_into_gross_discount_and_tax_to_the_cent() -> None:
    day = date(2026, 3, 11)
    who = (day, "Alex", "pie", "Pie", "Food", "", False, 1000)
    added = sold(*who, 1000, 990, 90, 1000, False)
    assert (added.gross, added.discounts, added.net, added.tax, added.total) == (1000, 100, 900, 90, 990)
    inside = sold(*who, 1100, 1100, 100, 1000, True)  # the same tax, inside the price
    assert (inside.gross, inside.discounts, inside.net, inside.total) == (1000, 0, 1000, 1100)
    raised = sold(*who, 1000, 1200, 0, 0, False)  # the admin set a higher price
    assert (raised.discounts, raised.net) == (-200, 1200)
    back = returned(*who, 990, 90)
    assert (back.quantity, back.refunds, back.net, back.tax, back.total) == (-1000, 900, -900, -90, -990)
    for shelf in range(1, 400):
        for points in (500, 725, 1300):
            line = sold(*who, shelf, shelf * 9 // 10, shelf // 20, points, True)
            assert line.total == shelf * 9 // 10


def test_dates_are_named_and_stepped() -> None:
    assert dates(date(2026, 3, 1), date(2026, 3, 14)).label == "Mar 1 to Mar 14, 2026"
    assert dates(date(2025, 12, 30), date(2026, 1, 2)).label == "Dec 30, 2025 to Jan 2, 2026"
    assert dates(date(2026, 3, 1), date(2026, 3, 1)).label == "Sun, Mar 1, 2026"
    with pytest.raises(ValueError):
        dates(date(2026, 3, 2), date(2026, 3, 1))
    assert step_month(date(2026, 3, 31), -1) == date(2026, 2, 28)
    assert step_month(date(2026, 12, 31), 2) == date(2027, 2, 28)


def test_a_layout_names_only_what_the_till_can_report() -> None:
    for bad in ({"report": "stock"}, {"group": "payee"}, {"columns": ("profit",)}, {"period": "dates"}):
        with pytest.raises(ValueError):
            Layout(**bad)  # type: ignore[arg-type]


def test_every_way_of_paying_is_kept_apart_and_refunds_go_where_they_went(till: Till, desk: ReportDesk) -> None:
    for number, method in enumerate(("Debit", "Credit", "Invoice")):
        sale = new_sale(till, "bread")
        pay_with(sale, method, sale.due)
        ring(till, method, sale)
        assert number + 1 == till.sale_count()
    split = new_sale(till, "bread", "bread", "coffee")  # $15.75, $13.00 of it for vouchers
    split.pay_other("Voucher", 1500)
    split.pay_cash(1000)
    ring(till, "split", split, "Sam")
    odd = new_sale(till, "cookie")
    odd.set_line_discount(0, "override", 177, "Admin")  # $1.77 is $1.75 in cash
    odd.pay_cash(200)
    ring(till, "odd", odd, "Sam")
    give_back(till, "r1", 1, [1000], cash_instead=True)  # debit, given back as cash
    give_back(till, "r2", 2, [1000])
    table = made(desk, "method")
    assert [row[:5] for row in table.rows] == [
        ("Cash", 2, 275 + 175, 650, -200),
        ("Debit", 1, 650, 0, 650),
        ("Credit", 1, 650, 650, 0),
        ("Town voucher", 1, 1300, 0, 1300),
        ("Invoice", 1, 650, 0, 650),
    ]
    day = till.day_totals()
    assert table.total == ("Total", 6, sum(dict(day.sales_by_method).values()), 1300, 2400)
    assert dict(table.lines) == {
        "Total of the goods, tax included": 2402,
        "Cash rounding": -2,
        "Taken less given back": 2400,
    }
    clerks = made(desk, "clerk")
    assert by_name(clerks, "Total") == {"Alex": 1950, "Riley": -1300, "Sam": 1752}  # whoever gave it back
    assert ("Of that, Town voucher", 1300) in clerks.lines


def test_typed_and_scale_weights_and_custom_amounts_are_told_apart(till: Till, desk: ReportDesk) -> None:
    sale = new_sale(till, "bread")
    sale.add_weighed(till.products["cheese"], 400, typed_weight=True)
    sale.add_weighed(till.products["cheese"], 1100, 100, "scale")
    sale.add_weighed(till.products["nuts"], 250)
    sale.add_custom(450, "Gift wrap")
    sale.add_custom(100)
    sale.pay_exact("Debit", sale.due)
    number = ring(till, "a", sale)
    give_back(till, "r", number, [0, 100, 0, 0, 0, 0])
    table = made(desk, "product", only="total")  # the weights are shown whatever is chosen
    typed, scale = column(table, "Typed weight"), column(table, "Scale weight")
    rows = {row[0]: row for row in table.rows}
    assert (rows["Cheese"][typed], rows["Cheese"][scale]) == ({"kg": 300}, {"kg": 1000})
    assert rows["Roasted nuts"][scale] == {"kg": 250} and rows["Bread loaf"][typed] == {}
    assert {"Custom amount: Gift wrap", "Custom amount"} <= set(rows)
    view = desk.view()
    assert next(r["below"] for r in view["rows"] if r["name"] == "Cheese") == "Typed 0.3 kg   Scale 1 kg"
    table = made(desk, "category", only="quantity total")
    assert by_name(table, "Quantity") == {"By weight": {"kg": 1550}, "Custom amounts": {"": 2000}, "Food": {"": 1000}}
    assert quantities_text(table.total[1]) == "3 + 1.55 kg"
    head, *rest = csv.reader(io.StringIO(export_csv(table)))
    assert head[:5] == ["Category", "Quantity (pieces)", "Quantity (kg)", "Total", "Typed weight (kg)"]
    assert rest[0][:3] == ["By weight", "", "1.55"] and rest[1][:3] == ["Custom amounts", "2", ""]


def test_a_sale_keeps_the_category_and_a_renamed_product_has_one_row(till: Till, desk: ReportDesk) -> None:
    from dataclasses import replace

    for number, (name, category) in enumerate((("Coffee", "Drinks"), ("Filter coffee", "Hot"))):
        till.put_product(replace(till.products["coffee"], name=name, category=category))
        sale = new_sale(till, "coffee")
        sale.pay_exact("Debit", sale.due)
        ring(till, str(number), sale)
    assert by_name(made(desk, "product"), "Quantity") == {"Filter coffee": {"": 2000}}
    assert by_name(made(desk, "category"), "Total") == {"Drinks": 275, "Hot": 275}


def test_periods_take_in_whole_days_and_refunds_count_when_they_are_made(
    till: Till, desk: ReportDesk, clock: Clock
) -> None:
    whens = {
        "month before": datetime(2026, 2, 28, 23, 59, 59),
        "month": datetime(2026, 3, 1, 0, 0),
        "week before": datetime(2026, 3, 8, 23, 59, 59),
        "week": datetime(2026, 3, 9, 0, 0),
        "yesterday": datetime(2026, 3, 10, 23, 59, 59),
        "today": datetime(2026, 3, 11, 0, 0),
    }
    for name, at in whens.items():
        clock.at = at
        sale = new_sale(till, "bread")
        sale.pay_exact("Debit", 650)
        ring(till, name, sale)
    clock.at = NOON
    give_back(till, "r", 1, [1000])
    counts = {
        period: made(desk, "day", period).total[column(desk.table, "Total")] / 650  # type: ignore[arg-type]
        for period in ("today", "yesterday", "week", "last_week", "month", "last_month", "close")
    }
    assert counts == {
        "today": 0, "yesterday": 1, "week": 2, "last_week": 1, "month": 4, "last_month": 1, "close": 5,
    }  # fmt: skip
    days = made(desk, "day", "last_month")
    assert [row[0] for row in days.rows] == [date(2026, 2, 28)] and shown(
        days.rows[0][0], "date"
    ) == "Sat, Feb 28, 2026"
    desk.change()
    desk.choose_period("dates")
    assert desk.first == desk.last == NOON.date()
    desk.open_calendar("first")
    desk.pick_date(date(2026, 2, 11))
    desk.open_calendar("last")
    desk.pick_date(NOON.date() + timedelta(days=1))  # there are no sales tomorrow
    desk.close_calendar()
    assert (desk.first, desk.last) == (date(2026, 2, 11), NOON.date())
    desk.open_calendar("last")
    desk.pick_date(date(2026, 1, 11))
    assert desk.first == desk.last == date(2026, 1, 11)
    desk.open_calendar("first")
    desk.pick_date(date(2026, 2, 11))
    desk.open_calendar("last")
    desk.pick_date(date(2026, 2, 28))
    desk.show()
    assert desk.label == "Feb 11 to Feb 28, 2026" and desk.table and len(desk.table.rows) == 1


def test_vouchers_to_claim_are_those_taken_less_those_given_back(till: Till, desk: ReportDesk, clock: Clock) -> None:
    sale = new_sale(till, "bread", "bread", "bread")  # $19.50
    sale.pay_other("Voucher", 1500)
    sale.pay_cash(sale.cash_due)
    first = ring(till, "a", sale)
    sale = new_sale(till, "jam")  # $7.99, so $2.01 of the vouchers is not used
    sale.pay_other("Voucher", 1000)
    ring(till, "b", sale)
    clock.at += timedelta(hours=1)
    give_back(till, "r", first, [2000])
    table = made(desk, "payment")
    face, used = column(table, "Face value"), column(table, "Used")
    assert [(row[1], row[2], row[face], row[used]) for row in table.rows] == [
        (1, 3, 1500, 1500), (2, 2, 1000, 799), (1, -2, -1000, -1000),
    ]  # fmt: skip
    assert table.total[2] == 3 and (table.total[face], table.total[used]) == (1500, 1299)
    assert table.lines == (("Town voucher, 3 \u00d7 $5.00", 1500),)
    assert [row[column(table, "Entry")] for row in table.rows] == ["Taken", "Taken", "Given back"]
    kept = {row[0]: row[4] for row in made(desk, "method").rows}
    assert kept["Town voucher"] == 1299  # the day close counts what vouchers paid for, not their face value


def test_payouts_are_reported_by_payee_and_one_by_one(till: Till, desk: ReportDesk) -> None:
    service = PayoutService(till, 5)
    kind = service.put_kind(PayeeKind(0, "Pickers"))
    ash, jules = (service.put_payee(Payee(0, kind, name)) for name in ("Ash", "Jules"))
    hours = Order(ash, 12938, CASH, "=note", 1725, "hour", 7500)
    for number, order in enumerate((hours, Order(ash, 5000, OTHER), Order(jules, 2000, CASH))):
        assert service.pay(str(number), order, "Alex", "1234", 0.0)[0]
    assert service.reverse("undo", 3, "Alex", "Paid twice", "1234", 0.0)[0]
    table = made(desk, "payee")
    assert table.rows == (("Ash", "Pickers", 12940, 5000, 17940), ("Jules", "Pickers", 0, 0, 0))
    assert dict(table.lines) == {"Before cash rounding": 17938, "Cash rounding": 2}
    assert table.total[2] == till.day_totals().payouts
    every = made(desk, "payout")
    assert [row[1] for row in every.rows] == [1, 2, 3, 4] and every.rows[3][-1] == 3
    rows = list(csv.DictReader(io.StringIO(desk.export()[1].split("\r\n\r\n")[0])))
    assert (rows[0]["Rate"], rows[0]["Quantity"], rows[0]["Before rounding"]) == ("17.25", "7.5", "129.38")
    assert (rows[0]["Note"], rows[3]["Cash drawer"], rows[4]["Payee"]) == ("'=note", "-20.00", "Total")
    assert service.reverse("undo hours", 1, "Alex", "Wrong amount", "1234", 0.0)[0]  # takes the hours back too
    made(desk, "payout")
    rows = list(csv.DictReader(io.StringIO(desk.export()[1].split("\r\n\r\n")[0])))
    assert (rows[4]["Rate"], rows[4]["Quantity"], rows[4]["Before rounding"]) == ("17.25", "-7.5", "-129.38")
    assert rows[3]["Quantity"] == ""  # that one had none


def _payout(
    entry_id: int,
    payee_id: int,
    payee: str,
    kind: str,
    amount: int,
    source: str = CASH,
    paid: int | None = None,
    reverses: int | None = None,
) -> Payout:
    return Payout(
        id=entry_id,
        at="2026-03-11T12:00:00Z",
        payee_id=payee_id,
        payee=payee,
        kind=kind,
        rate=None,
        unit="",
        quantity=None,
        amount=amount,
        paid=amount if paid is None else paid,
        source=source,
        note="",
        clerk="Alex",
        authorised_by="Alex",
        reverses=reverses,
    )


def test_payout_table_by_payee_handles_empty_renames_ties_and_zero_net() -> None:
    empty = payout_table("payee", (), lambda _: NOON)
    assert empty.rows == ()
    assert empty.total == ("Total", None, 0, 0, 0)
    assert empty.lines == ()

    # Distinct payees sharing the same casefolded (name, kind) keep first-appearance order,
    # renamed payees take their latest (name, kind), and zero-net reversals stay in rows.
    payouts = [
        _payout(1, 20, "sam", "Pickers", 1000, CASH),
        _payout(2, 10, "Alex Old", "Crew", 1003, CASH, paid=1005),
        _payout(3, 30, "SAM", "pickers", 500, OTHER),
        _payout(4, 40, "Zeroed", "Suppliers", 750, CASH),
        _payout(5, 40, "Zeroed", "Suppliers", -750, CASH, reverses=4),
        _payout(6, 10, "Alex New", "Leads", 2000, OTHER),
        _payout(7, 20, "sam", "Pickers", 250, OTHER),
    ]
    table = payout_table("payee", payouts, lambda _: NOON)
    assert table.rows == (
        ("Alex New", "Leads", 1005, 2000, 3005),
        ("sam", "Pickers", 1000, 250, 1250),
        ("SAM", "pickers", 0, 500, 500),
        ("Zeroed", "Suppliers", 0, 0, 0),
    )
    assert table.total == ("Total", None, 2005, 2750, 4755)
    assert table.lines == (("Before cash rounding", 4753), ("Cash rounding", 2))


def test_payout_table_by_payee_scans_payouts_in_a_single_pass() -> None:
    class CountingPayouts(Sequence[Payout]):
        def __init__(self, items: list[Payout]) -> None:
            self._items = items
            self.passes = 0
            self.yielded = 0

        def __len__(self) -> int:
            return len(self._items)

        @overload
        def __getitem__(self, index: int) -> Payout: ...

        @overload
        def __getitem__(self, index: slice) -> Sequence[Payout]: ...

        def __getitem__(self, index: int | slice) -> Payout | Sequence[Payout]:
            return self._items[index]

        def __iter__(self) -> Iterator[Payout]:
            self.passes += 1
            for item in self._items:
                self.yielded += 1
                yield item

    payees = 200
    total_payouts = 2_000
    items = [
        _payout(
            i + 1,
            (i % payees) + 1,
            f"Payee {(i % payees) + 1:04d}",
            "Pickers" if i % 2 == 0 else "Suppliers",
            1000 if i % 2 == 0 else 2500,
            CASH if i % 2 == 0 else OTHER,
        )
        for i in range(total_payouts)
    ]
    counted = CountingPayouts(items)
    table = payout_table("payee", counted, lambda _: NOON)
    assert counted.passes == 1
    assert counted.yielded == total_payouts
    assert len(table.rows) == payees
    assert table.total == ("Total", None, 1_000_000, 2_500_000, 3_500_000)


def test_the_file_is_safe_in_a_spreadsheet_and_replaces_nothing(tmp_path: Path) -> None:
    day = date(2026, 3, 11)
    entries = [
        sold(day, "Alex", "x", '=HYPERLINK("http://x")', "+Food", "", False, 1000, 500, 500, 0, 0, False),
        returned(day, "Alex", "y", "Caf\u00e9, large", "Food", "", False, 1000, 700, 0),
    ]
    table = sales_table("product", tuple(COLUMNS), entries, Payments((Way("Cash", 1, 500, 700),), 500, 0, 700, 700))
    text = export_csv(table, [("Period", "@today")])
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == ["Product", *COLUMNS.values()]
    assert rows[1][0] == '\'=HYPERLINK("http://x")' and rows[-1] == ["Period", "'@today"]
    assert rows[2] == [
        "Caf\u00e9, large",
        "-1",
        "0.00",
        "0.00",
        "7.00",
        "-7.00",
        "0.00",
        "-7.00",
        "",
        "",
        "",
    ]  # numbers stay numbers
    first = write_report_file(tmp_path, "sales.csv", text)
    second = write_report_file(tmp_path, "sales.csv", text)
    assert (first.name, second.name) == ("sales.csv", "sales-2.csv")
    saved = first.read_bytes()
    assert saved.startswith(b"\xef\xbb\xbf")
    assert saved.decode("utf-8-sig") == text
    with pytest.raises(OSError):
        write_report_file(tmp_path / "gone", "sales.csv", text)


def test_records_that_disagree_are_never_reported_as_right(till: Till, desk: ReportDesk) -> None:
    sale = new_sale(till, "bread")
    sale.pay_exact("Debit", 650)
    ring(till, "a", sale)
    assert not made(desk, "product").problem
    till.store.db.execute("DROP TRIGGER sale_line_no_update")  # only to simulate corrupt records
    till.store.db.execute("UPDATE sale_line SET net = net - 1")
    assert "$0.01" in made(desk, "product").problem
    till.store.db.execute("DROP TABLE refund")
    desk.change()
    with pytest.raises(ValueError, match="could not be made"):
        desk.show()
    assert desk.table is None


def test_layouts_are_saved_picked_changed_and_deleted(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    desk = ReportDesk(till, lambda: NOON)
    desk.choose_group("category")
    for name in ("quantity", "gross", "discounts", "refunds", "net", "tax"):
        assert desk.toggle_column(name) == ""
    assert "at least one" in desk.toggle_column("total")
    desk.choose_period("dates")
    desk.open_calendar("first")
    desk.pick_date(NOON.date() - timedelta(days=3))
    assert desk.save_as("  Month   end ") == "" and not desk.changed
    assert "already" in desk.save_as("month END") and desk.save_as("") == "Type a name."
    till.close()

    till, _ = open_past_setup(tmp_path)
    desk = ReportDesk(till, lambda: NOON + timedelta(days=30))
    saved = desk.view()["layouts"]
    assert [layout["name"] for layout in saved] == ["Month end"]
    desk.pick_layout(saved[0]["id"])
    assert (desk.group, desk.columns, desk.period) == ("category", {"total"}, "dates")
    assert (desk.first, desk.last) == (NOON.date() - timedelta(days=3), NOON.date())
    desk.choose_period("month")
    assert desk.changed
    desk.save_changes()
    assert not desk.changed and ReportStore(till.store).layouts()[0].period == "month"
    desk.choose_group("method")  # none of its columns was chosen
    assert [c["key"] for c in desk.view()["columns"] if c["on"]] == ["quantity", "gross", "refunds", "net"]
    desk.choose_report("vouchers")
    assert desk.view()["layouts"] == []  # each report has its own
    desk.choose_report("sales")
    desk.pick_layout(saved[0]["id"])
    desk.remove_layout()  # not asked for yet
    assert desk.layouts
    desk.ask_remove()
    desk.keep_layout()
    desk.remove_layout()
    assert desk.layouts
    till.store.db.execute("CREATE TRIGGER full BEFORE INSERT ON report_layout BEGIN SELECT RAISE(ABORT, 'full'); END")
    with pytest.raises(SaveFailed):
        desk.save_as("Another")
    desk.ask_remove()
    desk.remove_layout()
    assert not desk.layouts and desk.view()["layout"] == ""
    till.close()


def test_sales_from_before_reports_get_the_category_their_product_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = create_key(tmp_path / "till.key")
    with monkeypatch.context() as old:
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:15])
        db = database.connect(tmp_path / "till.db", key)
        db.execute("INSERT INTO product (key, name, price, category) VALUES ('bread', 'Bread loaf', 650, 'Food')")
        db.execute("INSERT INTO sale (id, checkout, at, clerk, total, rounding) VALUES (1, 'a', ?, 'Alex', 950, 0)",
                   (Clock()(),))  # fmt: skip
        for position, (product, price) in enumerate((("bread", 650), ("", 300))):
            db.execute(
                "INSERT INTO sale_line (sale_id, position, product_key, name, price, unit, quantity, net, typed_weight,"
                " voucher_ok, tax_points, tax, tax_included) VALUES (1, ?, ?, 'Loaf', ?, '', 1000, ?, 0, 0, 0, 0, 0)",
                (position, product, price, price),
            )
        db.execute("INSERT INTO payment VALUES (1, 0, 'Cash', 950, 950, 0, 0, 0, 0)")
        db.close()
    db = database.connect(tmp_path / "till.db", key)
    assert [entry.category for entry in ReportStore(Store(db)).entries(Reach())] == ["Food", ""]
    db.close()


def cash_paid(every: Table) -> int:
    return sum(row[column(every, "Cash drawer")] or 0 for row in every.rows)


# ----- against the day close, with sales nobody would think of -----


def random_sale(till: Till, chance: Random) -> Sale:
    """Any basket. The product is as the till has it, so its marks are too."""
    settings = TaxSettings(chance.random() < 0.7, chance.random() < 0.5, demo.TAX.rates, "standard")
    sale = Sale(cash_step=5, tax=settings, methods=till.methods)
    for _ in range(chance.randint(1, 5)):
        if chance.random() < 0.15:
            sale.add_custom(chance.randint(1, 5000), chance.choice(("", "Gift wrap", "=1+1")))
            continue
        product = till.products[chance.choice(demo.PRODUCTS).key]
        if product.weighed:
            tare = chance.choice((0, 0, 35))
            sale.add_weighed(
                product, chance.randint(40, 2500), tare, "manual" if tare else "", chance.random() < 0.5
            )  # fmt: skip
        else:
            sale.add(product, chance.choice((1000, 1000, 2000, 3000, 4000)))
    for index in range(len(sale.lines)):
        if chance.random() < 0.3:
            kind = chance.choice(("amount", "percent", "override"))
            most = {"amount": 900, "percent": 10000, "override": 3000}[kind]
            sale.set_line_discount(index, kind, chance.randint(1, most), "Admin")
    if chance.random() < 0.3:
        by = {"points": chance.randint(1, 9000)} if chance.random() < 0.5 else {"amount": chance.randint(1, 1500)}
        sale.set_discount(Discount("Admin", **by))
    return sale


OTHERS = (
    OtherMethod("gift", "Gift certificate", same_form=True, change=True),
    OtherMethod("coupon", "Paper coupon", face=200, change=True),
    OtherMethod("tokens", "Market token", face=100, restricted=True, same_form=True),
    OtherMethod("meal", "Meal card", restricted=True, same_form=True),
    OtherMethod("link", "Pay link"),
)


def pay_other_ways(sale: Sale, chance: Random) -> None:
    for method in ("Voucher", *(other.key for other in OTHERS)):
        most = sale.due_for(method)
        if not most or sale.refuses(method) or chance.random() > 0.3:
            continue
        rules = sale.rules_for(method)
        if rules.denomination:
            sale.pay_other(method, rules.denomination * chance.randint(1, -(-most // rules.denomination)))
        else:
            more = chance.randint(0, 900) if rules.change else 0
            sale.pay_other(method, chance.choice((most + more, chance.randint(1, most))))


def pay_somehow(sale: Sale, chance: Random) -> None:
    pay_other_ways(sale, chance)
    for method in ("Debit", "Credit", "Invoice"):
        if sale.due > 0 and chance.random() < 0.3:
            pay_with(sale, method, chance.choice((sale.due, chance.randint(1, sale.due))))
    if sale.due > 0:
        sale.pay_cash(sale.cash_due + chance.choice((0, 0, 500)) if sale.cash_due else 0)


@pytest.mark.parametrize("seed", range(6))
def test_random_days_add_up_to_what_the_day_close_counted(
    till: Till, desk: ReportDesk, clock: Clock, seed: int
) -> None:
    chance = Random(seed)
    for method in OTHERS:
        till.put_method(method)
    for product in list(till.products.values()):
        marks = {key for key in ("Voucher", "tokens", "meal") if chance.random() < 0.6}
        till.put_product(replace(product, eligible=frozenset(marks)))
    service, invoices = PayoutService(till, 5), InvoiceService(till, 5)
    in_drawer = 0  # counted by hand here, from what the clerk takes and gives
    payee = service.put_payee(Payee(0, service.put_kind(PayeeKind(0, "Staff")), "Robin"))
    rate = service.put_rate(Rate(0, "hour", 1725))
    assert rate
    clock.at = datetime(2026, 2, 26, 9, 0)
    closed = []
    refunds = reversals = paid_invoices = 0
    for step in range(200):
        clock.at += timedelta(minutes=chance.randint(0, 90))
        if chance.random() < 0.03:
            clock.at -= timedelta(hours=3)  # somebody set the clock back
        what = chance.random()
        if what < 0.62 or not till.sale_count():
            sale = random_sale(till, chance)
            if chance.random() < 0.08 and sale.due > 5:
                sale.pay_cash(5)
                till.reverse_payments(str(step), str(step), "Sam", sale, frozenset(), "1234", 0.0)
                reversals += 1
            pay_somehow(sale, chance)
            for payment in sale.payments:
                in_drawer += (payment.received if payment.method == "Cash" else 0) - payment.change
            ring(till, str(step), sale, chance.choice(demo.CLERKS))
        elif what < 0.88:
            number = chance.randint(1, till.sale_count())
            past = till.past_sale(number)
            left = [line.quantity - line.returned for line in past.lines]
            back = [  # part of a weight can come back, but only whole pieces
                chance.choice((0, some, some // 2 // step_of * step_of))
                for some, step_of in ((some, 10 if past.weighed(i) else 1000) for i, some in enumerate(left))
            ]
            if not any(back):
                continue
            instead = chance.random() < 0.3
            try:
                ways = len(till.quotes(number, back, instead))
            except RefundBlocked:
                continue
            in_drawer -= give_back(till, f"r{step}", number, back, instead, chance.randrange(ways)).cash
            refunds += 1
        elif what < 0.93:
            owed = InvoiceStore(till.store).invoices(True, 50)
            if owed:
                invoice, way = chance.choice(owed), chance.choice(WAYS)
                assert invoices.mark_paid(f"i{step}", invoice, way, "", "Alex", "1234", 0.0)[0]
                in_drawer += invoices.to_take(invoice, way) if way == "Cash" else 0
                paid_invoices += 1
                if chance.random() < 0.25:
                    now = InvoiceStore(till.store).invoice(invoice.number)
                    assert invoices.undo_paid(f"n{step}", now, "Not paid after all", "Alex", "1234", 0.0)[0]
                    in_drawer -= invoices.to_take(invoice, way) if way == "Cash" else 0
        elif what < 0.96:
            order = Order(payee, chance.randint(100, 20000), chance.choice((CASH, OTHER)))
            paid = service.pay(f"p{step}", order, "Alex", "1234", 0.0)[0]
            assert paid
            in_drawer -= paid.paid if paid.source == CASH else 0
            if chance.random() < 0.3:
                service.reverse(f"u{step}", paid.id, "Alex", "Paid twice", "1234", 0.0)
                in_drawer += paid.paid if paid.source == CASH else 0
        else:
            day = till.day_totals()
            till.close_day("Admin", day, 0, 0)
            closed.append(day)
    closed.append(till.day_totals())
    assert refunds > 15 and reversals and len(closed) > 2 and paid_invoices > 2
    assert in_drawer == sum(day.cash_sales + day.invoice_cash - day.cash_refunds - day.payouts for day in closed)

    whole = {group: [0] * len(COLUMNS) for group in GROUPS[SALES] if group != "method"}
    paid_out = 0
    for back, day in enumerate(reversed(closed)):
        ways = made(desk, "method", back=back)
        assert not ways.problem, (seed, back)
        taken = {row[0]: row[2] for row in ways.rows if row[2]}
        given = {row[0]: row[3] for row in ways.rows if row[3]}
        assert taken == {till.method_name(method): amount for method, amount in day.sales_by_method if amount}
        assert given == {till.method_name(method): amount for method, amount in day.refunds_by_method}
        came_in = [(label, amount) for label, amount in ways.lines if label.startswith("Invoice money")]
        assert came_in == [(f"Invoice money, {way.lower()}", amount) for way, amount in day.invoices_by_way]
        lines = dict(ways.lines)
        kept = lines["Taken less given back"]
        assert kept == sum(taken.values()) - sum(given.values()) == ways.total[4]
        assert 2 * kept == sum(amount for _, amount in ways.lines) - sum(amount for _, amount in came_in)
        for group, sums in whole.items():
            table = made(desk, group, back=back)
            total = column(table, "Total")
            for at in range(2, total + 1):  # each money column is the sum of its rows
                assert table.total[at] == sum(row[at] for row in table.rows)
                sums[at - 2] += table.total[at]
            _, _, gross, off, returns, net, tax, all_in, *_ = table.total
            assert net == gross - off - returns and all_in == net + tax == lines["Total of the goods, tax included"]
            if group == "product":
                for row in table.rows:
                    if weighed := row[1].get("kg"):
                        assert weighed == row[-2].get("kg", 0) + row[-1].get("kg", 0)
        payouts = made(desk, "payee", back=back)
        assert payouts.total[2] == day.payouts == cash_paid(made(desk, "payout", back=back))
        paid_out += payouts.total[4]

    # The same records by the calendar: every one is in one day, whatever the closes did.
    first = date(2026, 2, 20)
    desk.change()
    for group, sums in whole.items():
        desk.choose_report("sales")
        desk.choose_group(group)
        desk.choose_period("dates")
        desk.first, desk.last = first, clock.at.date() + timedelta(days=1)
        desk.show()
        assert desk.table and list(desk.table.total[2:8]) == sums[:6]
        if group == "day":
            for row in desk.table.rows:
                desk.change()
                desk.first = desk.last = row[0]
                desk.show()
                assert desk.table and [found[:8] for found in desk.table.rows] == [row[:8]]
        desk.change()
    assert paid_out == till.store.db.execute("SELECT coalesce(sum(paid), 0) FROM payout").fetchone()[0]


class _PlanSpy:
    """Record EXPLAIN QUERY PLAN output for every SELECT executed through a store."""

    def __init__(self, db: database.Connection) -> None:
        self._db = db
        self.plans: list[tuple[str, list[str]]] = []

    def execute(self, sql: str, params: tuple[object, ...] = ()) -> object:
        if sql.lstrip().upper().startswith("SELECT"):
            rows = self._db.execute(f"EXPLAIN QUERY PLAN {sql}", params).fetchall()
            self.plans.append((sql, [row[3] for row in rows]))
        return self._db.execute(sql, params)


def test_report_queries_use_epoch_indexes_and_scope_voucher_payments(till: Till, clock: Clock) -> None:
    sale = new_sale(till, "bread", "bread")
    sale.pay_other("Voucher", 1000)
    sale.pay_cash(sale.cash_due)
    first = ring(till, "s1", sale)
    give_back(till, "r1", first, [1000])

    spy = _PlanSpy(till.store.db)
    reports = ReportStore(till.store)
    reports.db = spy

    start = int(NOON.replace(hour=0, minute=0, second=0).timestamp())
    reach = Reach(seconds=(start, start + 86400))
    reports.entries(reach)
    reports.payments(reach)
    voucher_start = len(spy.plans)
    reports.vouchers(reach)
    reports.vouchers(Reach())
    voucher_plans = [line for _, lines in spy.plans[voucher_start:] for line in lines]
    reports.payouts(reach)

    all_lines = [line for _, lines in spy.plans for line in lines]
    joined = "\n".join(all_lines)
    for index in (
        "sale_by_epoch",
        "refund_by_epoch",
        "payout_by_epoch",
        "invoice_payment_by_epoch",
        "payment_reversal_by_epoch",
    ):
        assert any("SEARCH " in line and index in line for line in all_lines), (index, joined)
    assert not any(line.startswith("SCAN ") for line in all_lines), joined
    assert not any("CO-ROUTINE" in line or "SCAN payment" in line for line in voucher_plans), "\n".join(voucher_plans)


def test_vouchers_scopes_restricted_and_mixed_offset_refunds(till: Till) -> None:
    from datetime import timezone

    meal = OtherMethod("meal", "Meal card", restricted=True, same_form=True)
    gift = OtherMethod("gift", "Gift certificate", same_form=True, change=True)
    till.put_method(meal)
    till.put_method(gift)
    till.put_product(replace(till.products["bread"], eligible=frozenset({"Voucher", "meal"})))

    tz_west = timezone(timedelta(hours=-5))
    tz_east = timezone(timedelta(hours=5, minutes=30))
    moment = datetime(2026, 3, 11, 14, 0, tzinfo=UTC)

    till.store.clock = lambda: moment.astimezone(tz_west).isoformat(timespec="seconds")
    sale1 = new_sale(till, "bread")
    sale1.pay_other("meal", 650)
    n1 = ring(till, "m1", sale1)

    till.store.clock = lambda: (moment + timedelta(minutes=5)).astimezone(tz_east).isoformat(timespec="seconds")
    sale2 = new_sale(till, "bread")
    sale2.pay_other("gift", 650)
    n2 = ring(till, "g1", sale2)

    till.store.clock = lambda: (moment + timedelta(minutes=10)).astimezone(tz_east).isoformat(timespec="seconds")
    give_back(till, "rm1", n1, [1000])
    give_back(till, "rg1", n2, [1000])

    start = int(moment.timestamp()) - 60
    end = int(moment.timestamp()) + 3600
    found = ReportStore(till.store).vouchers(Reach(seconds=(start, end)))
    assert [(e.method, e.receipt, e.back, e.face, e.used) for e in found] == [
        ("meal", n1, False, 650, 650),
        ("meal", n1, True, -650, -650),
    ]


def test_epoch_indexes_upgrade_existing_database_and_pass_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = create_key(tmp_path / "till.key")
    with monkeypatch.context() as old:
        before_epoch_indexes = 21  # Catalogue pictures and invoice-payment indexes already exist.
        old.setattr(database, "MIGRATIONS", database.MIGRATIONS[:before_epoch_indexes])
        db = database.connect(tmp_path / "till.db", key)
        db.execute(
            "INSERT INTO product (key, name, price, category, counted) VALUES ('bread', 'Bread', 650, 'Food', 1)"
        )
        db.execute(
            "INSERT INTO sale (id, checkout, at, clerk, total, rounding)"
            " VALUES (1, 'c1', '2026-03-11T12:00:00-05:00', 'Alex', 650, 0)"
        )
        db.execute("INSERT INTO payment VALUES (1, 0, 'Invoice', 650, 650, 0, 0, 0, 0, 0)")
        db.execute(
            "INSERT INTO refund (id, request, sale_id, at, clerk, reason, money, money_paid, handover)"
            " VALUES (1, 'r1', 1, '2026-03-11T13:00:00+05:30', 'Alex', 'Damaged', 650, 650, 'cash')"
        )
        db.execute(
            "INSERT INTO payment_reversal"
            " VALUES (1, 'v1', 0, 'c2', '2026-03-11T12:30:00+00:00', 'Alex', 'Cash', 100, 100, 'Admin')"
        )
        db.execute("INSERT INTO invoice VALUES (1, 'Maple Hall', '', 650)")
        db.execute(
            "INSERT INTO invoice_payment"
            " VALUES (1, 'ip1', '2026-03-11T14:00:00-04:00', 1, 'Cash', 650, 650, '', 'Alex', 'Admin', NULL)"
        )
        db.execute("INSERT INTO payee_kind VALUES (1, 'Staff', 0, 1)")
        db.execute("INSERT INTO payee VALUES (1, 1, 'Robin', 1)")
        db.execute(
            "INSERT INTO payout VALUES (1, 'p1', '2026-03-11T15:00:00+02:00', 1, 'Robin', 'Staff',"
            " NULL, '', NULL, 500, 500, 'cash', '', 'Alex', 'Admin', NULL)"
        )
        db.execute(
            "INSERT INTO stock_movement VALUES (1, 'bread', '2026-03-11T09:00:00+00:00', 'received', 5000, NULL, '')"
        )
        db.close()

    db = database.connect(tmp_path / "till.db", key)
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == len(database.MIGRATIONS)
        indexes = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()}
        expected = {
            "sale_by_epoch",
            "refund_by_epoch",
            "payout_by_epoch",
            "invoice_payment_by_epoch",
            "payment_reversal_by_epoch",
            "stock_by_kind_id",
        }
        assert expected <= indexes

        copy_path = tmp_path / "copy.db"
        database.backup(db, copy_path, key)
        copy = database.connect(copy_path, key)
        try:
            copy_indexes = {
                row[0] for row in copy.execute("SELECT name FROM sqlite_master WHERE type = 'index'").fetchall()
            }
            assert expected <= copy_indexes
            assert copy.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert copy.execute("PRAGMA foreign_key_check").fetchall() == []
        finally:
            copy.close()
    finally:
        db.close()


def test_calendar_date_selection_bounds_and_clamping(till: Till) -> None:
    today = date(2026, 3, 11)
    desk = ReportDesk(till, lambda: datetime(2026, 3, 11, 12, 0))
    desk.choose_period("dates")
    assert desk.view()["calendar"] == {}

    desk.open_calendar("first")
    cal = desk.view()["calendar"]
    assert (cal["which"], cal["monthLabel"], cal["canPrev"], cal["canNext"]) == ("first", "March 2026", True, False)
    by_day = {cell["day"]: cell for cell in cal["cells"] if cell["day"]}
    assert by_day[11]["enabled"] and by_day[11]["selected"] and by_day[11]["today"]
    assert not by_day[12]["enabled"]  # future dates are disabled

    # Picking a future date is ignored.
    desk.pick_date("2026-03-12")
    assert desk.first == today and desk.view()["calendar"]["which"] == "first"

    # Stepping to prior month enables month > and lets the owner pick a past date in one tap.
    desk.calendar_step_month(-1)
    cal = desk.view()["calendar"]
    assert (cal["monthLabel"], cal["canNext"]) == ("February 2026", True)
    desk.pick_date("2026-02-20")
    assert (desk.first, desk.last) == (date(2026, 2, 20), today)
    assert desk.view()["calendar"] == {}

    # Picking a `last` date earlier than `first` clamps `first` down to match.
    desk.open_calendar("last")
    desk.calendar_step_month(-1)
    desk.pick_date("2026-02-10")
    assert (desk.first, desk.last) == (date(2026, 2, 10), date(2026, 2, 10))

    # Picking a `first` date later than `last` clamps `last` up to match, and Today jumps to today.
    desk.open_calendar("first")
    desk.pick_today()
    assert (desk.first, desk.last) == (today, today)

    # Dates before EARLIEST are disabled and ignored.
    desk.open_calendar("first")
    desk.calendar_step_month(-400)
    cal = desk.view()["calendar"]
    assert (cal["monthLabel"], cal["canPrev"]) == ("January 2000", False)
    desk.pick_date("1999-12-31")
    assert desk.first == today and desk.view()["calendar"]["which"] == "first"
    desk.close_calendar()
    assert desk.view()["calendar"] == {}


def test_sales_by_hour_groups_chronologically_aggregates_days_attributes_refunds_and_exports_csv(
    till: Till, desk: ReportDesk, clock: Clock
) -> None:
    # Single-day sales at 23:15, 00:05, and 09:30, plus a same-hour sale on another day and a refund in hour 14.
    clock.at = datetime(2026, 3, 10, 9, 45)
    sale_prev = new_sale(till, "bread")
    sale_prev.pay_exact("Debit", sale_prev.due)
    ring(till, "prev-9", sale_prev)

    clock.at = datetime(2026, 3, 11, 23, 15)
    sale_late = new_sale(till, "coffee")
    sale_late.pay_exact("Debit", sale_late.due)
    ring(till, "late-23", sale_late)

    clock.at = datetime(2026, 3, 11, 0, 5)
    sale_midnight = new_sale(till, "tea")
    sale_midnight.pay_exact("Debit", sale_midnight.due)
    ring(till, "mid-0", sale_midnight)

    clock.at = datetime(2026, 3, 11, 9, 30)
    sale_morning = new_sale(till, "bread")
    sale_morning.pay_exact("Debit", sale_morning.due)
    morning_id = ring(till, "morn-9", sale_morning)

    clock.at = datetime(2026, 3, 11, 14, 20)
    give_back(till, "ref-14", morning_id, [1000])

    # Single day ("today" is 2026-03-11): chronological order, empty hours omitted, refund in hour 14.
    today_table = made(desk, "hour", "today")
    assert today_table.title == "Sales by hour"
    assert today_table.columns[0].title == "Hour"
    assert [row[0] for row in today_table.rows] == [
        "00:00 - 01:00",
        "09:00 - 10:00",
        "14:00 - 15:00",
        "23:00 - 24:00",
    ]
    assert by_name(today_table, "Total") == {
        "00:00 - 01:00": 999,
        "09:00 - 10:00": 650,
        "14:00 - 15:00": -650,
        "23:00 - 24:00": 275,
    }
    assert by_name(today_table, "Refunds") == {
        "00:00 - 01:00": 0,
        "09:00 - 10:00": 0,
        "14:00 - 15:00": 650,
        "23:00 - 24:00": 0,
    }

    # CSV export uses sales-by-hour-<when>.csv and includes the Hour column and rows.
    file_name, csv_text = desk.export()
    assert file_name == "sales-by-hour-2026-03-11.csv"
    rows = list(csv.reader(io.StringIO(csv_text)))
    assert rows[0] == ["Hour", *(COLUMNS[c] for c in DEFAULT_COLUMNS)]
    assert [row[0] for row in rows[1:5]] == [
        "00:00 - 01:00",
        "09:00 - 10:00",
        "14:00 - 15:00",
        "23:00 - 24:00",
    ]
    assert rows[5][0] == "Total" and rows[5][-1] == "12.74"

    # Multi-day ("week"): both 09:xx sales across Mar 10 and Mar 11 aggregate into 09:00 - 10:00.
    week_table = made(desk, "hour", "week")
    assert by_name(week_table, "Total") == {
        "00:00 - 01:00": 999,
        "09:00 - 10:00": 1300,
        "14:00 - 15:00": -650,
        "23:00 - 24:00": 275,
    }


def test_saved_hour_layout_persists_across_restarts(tmp_path: Path) -> None:
    till, _ = open_past_setup(tmp_path)
    desk = ReportDesk(till, lambda: NOON)
    desk.choose_group("hour")
    desk.choose_period("today")
    assert desk.save_as("Peak hours") == ""
    till.close()

    till, _ = open_past_setup(tmp_path)
    desk = ReportDesk(till, lambda: NOON)
    saved = desk.view()["layouts"]
    assert [layout["name"] for layout in saved] == ["Peak hours"]
    desk.pick_layout(saved[0]["id"])
    assert (desk.report, desk.group, desk.period) == (SALES, "hour", "today")
    till.close()


def _insert_day_close(
    till: Till,
    at: str,
    *,
    closed_by: str = "Admin",
    expected: int = 1000,
    counted: int = 1000,
    cash_sales: int = 1000,
) -> int:
    cursor = till.store.db.execute(
        "INSERT INTO day_close (at, closed_by, opening_float, cash_sales, cash_refunds, top_ups, drops,"
        " payouts, invoice_cash, expected, counted, last_sale, last_refund, last_event)"
        " VALUES (?, ?, 0, ?, 0, 0, 0, 0, 0, ?, ?, 0, 0, 0)",
        (at, closed_by, cash_sales, expected, counted),
    )
    till.store.db.commit()
    assert cursor.lastrowid is not None
    return int(cursor.lastrowid)


def test_day_close_bounded_queries(till: Till) -> None:
    reports = ReportStore(till.store)
    assert reports.last_close_at() is None
    assert reports.close_summary() == (0, 0)
    assert reports.close_history() == []

    # Mix of dates across today, 7d, 30d, and older, with balanced and variance closes.
    today = NOON.date()
    entries = [
        (45, 1000, 950),  # -50
        (30, 1000, 1000),  # 0 (outside 30d window: today - 29 .. today)
        (29, 1000, 1025),  # +25 (inside 30d)
        (15, 1000, 1000),  # 0
        (7, 1000, 900),  # -100 (outside 7d window: today - 6 .. today)
        (6, 1000, 1040),  # +40 (inside 7d)
        (3, 1000, 1000),  # 0
        (1, 1000, 980),  # -20
        (0, 1000, 1010),  # +10 (today)
        (0, 1000, 1000),  # 0 (today, newest)
    ]
    last_at = ""
    for days_ago, expected, counted in entries:
        moment = (NOON - timedelta(days=days_ago)).astimezone()
        last_at = moment.isoformat(timespec="seconds")
        _insert_day_close(till, last_at, expected=expected, counted=counted)

    assert reports.last_close_at() == last_at
    all_records = reports.close_history()
    assert len(all_records) == len(entries)

    presets: list[tuple[int, int] | None] = [
        None,
        dates(today, today).bounds(),
        dates(today - timedelta(days=6), today).bounds(),
        dates(today - timedelta(days=29), today).bounds(),
    ]
    for bounds in presets:
        for variance_only in (False, True):
            expected_rows = [
                r
                for r in all_records
                if (bounds is None or bounds[0] <= int(datetime.fromisoformat(r.at).timestamp()) < bounds[1])
                and (not variance_only or r.difference != 0)
            ]
            assert reports.close_summary(seconds=bounds, variance_only=variance_only) == (
                len(expected_rows),
                sum(r.difference for r in expected_rows),
            )
            paged: list[int] = []
            for offset in range(0, len(expected_rows) + 3, 3):
                chunk = reports.close_history(
                    seconds=bounds,
                    variance_only=variance_only,
                    limit=3,
                    offset=offset,
                )
                paged.extend(r.id for r in chunk)
            assert paged == [r.id for r in expected_rows]


def test_report_desk_closes_pagination_lazy_export_and_setup_guards(till: Till) -> None:
    desk = ReportDesk(till, lambda: NOON)
    assert desk.can_export is False
    desk.choose_report("closes")
    assert desk.table is None
    assert desk.can_export is True

    empty_view = desk.view()
    assert empty_view["pages"] == 1
    assert empty_view["page"] == 0
    assert empty_view["totalLabel"] == "0 closes"
    assert empty_view["rows"] == []

    # Empty-data CSV export is valid.
    fname, csv_text = desk.export()
    assert fname == "day-closes-2026-03-11.csv"
    empty_csv = list(csv.reader(io.StringIO(csv_text)))
    assert empty_csv[0][:5] == ["Date", "Admin", "Expected", "Counted", "Over / short"]
    assert empty_csv[1][0] == "Total (0 closes)"

    # Setup-only methods must not mutate hidden setup state or crash when report == CLOSES.
    orig_period, orig_group = desk.period, desk.group
    desk.choose_period("month")
    desk.open_calendar("first")
    desk.calendar_step_month(-1)
    desk.pick_date("2026-03-01")
    desk.look_back(1)
    desk.choose_group("product")
    desk.show()
    assert desk.report == "closes"
    assert desk.table is None
    assert desk.period == orig_period
    assert desk.group == orig_group
    assert desk.calendar_which == ""
    assert desk.back == 0

    # Insert 16 closes: oldest 15 have variance (-10 each), newest (today) is balanced (0).
    for i in range(15, 0, -1):
        at = (NOON - timedelta(days=i * 2)).astimezone().isoformat(timespec="seconds")
        _insert_day_close(till, at, expected=1000, counted=990)
    _insert_day_close(till, NOON.astimezone().isoformat(timespec="seconds"), expected=1000, counted=1000)

    desk.refresh_closes()
    assert desk.table is None
    v0 = desk.view()
    assert v0["totalLabel"] == "16 closes"
    assert v0["totalDifference"] == "$1.50 short"
    assert v0["pages"] == 3
    assert v0["page"] == 0
    assert len(v0["rows"]) == 7

    # Page turning loads each 7-row page from SQLite and clamps at ends.
    desk.turn(1)
    v1 = desk.view()
    assert v1["page"] == 1 and len(v1["rows"]) == 7
    assert {r["id"] for r in v0["rows"]}.isdisjoint({r["id"] for r in v1["rows"]})

    desk.turn(1)
    v2 = desk.view()
    assert v2["page"] == 2 and len(v2["rows"]) == 2

    desk.turn(1)  # clamped at last page
    assert desk.view()["page"] == 2

    # Export on CLOSES builds full CSV for all 16 matching rows regardless of current page.
    fname, full_csv = desk.export()
    assert fname == "day-closes-2026-03-11.csv"
    assert desk.table is None
    parsed = list(csv.reader(io.StringIO(full_csv)))
    assert parsed[0][:5] == ["Date", "Admin", "Expected", "Counted", "Over / short"]
    assert (
        len([r for r in parsed[1:] if r and not r[0].startswith("Total") and r[0] not in ("Report", "Period", "Made")])
        == 16
    )
    assert any(r and r[0] == "Total (16 closes)" and r[4] == "-1.50" for r in parsed)

    # Filter to today + variance_only -> zero matches, page clamped to 0, export still valid.
    desk.set_closes_date_preset("today")
    assert desk.view()["totalLabel"] == "1 close"
    assert desk.view()["page"] == 0
    desk.toggle_closes_variance_only()
    zero_view = desk.view()
    assert zero_view["totalLabel"] == "0 closes"
    assert zero_view["pages"] == 1
    assert zero_view["page"] == 0
    assert zero_view["rows"] == []
    _, zero_csv = desk.export()
    assert "Total (0 closes)" in zero_csv


def test_report_export_and_prepare_parity_with_layouts_and_missing_guard(till: Till, desk: ReportDesk) -> None:
    # Missing-report guard must trigger eagerly in both export() and prepare_export().
    assert desk.table is None
    with pytest.raises(ValueError, match="there is no report to export"):
        desk.export()
    with pytest.raises(ValueError, match="there is no report to export"):
        desk.prepare_export()

    # Build a sales report and save a layout.
    sale = new_sale(till, "bread")
    sale.pay_exact("Debit", sale.due)
    ring(till, "parity-1", sale)
    desk.choose_group("product")
    assert desk.save_as("Daily Sales") == ""
    desk.show()

    sync_name, sync_csv = desk.export()
    prepared = desk.prepare_export()
    # Modifying layout after prepare_export must not affect the snapshotted metadata.
    desk.change()
    desk.choose_period("month")
    prep_name, prep_csv = prepared()

    assert (sync_name, sync_csv) == (prep_name, prep_csv)
    rows = list(csv.reader(io.StringIO(sync_csv)))
    assert ["Layout", "Daily Sales"] in rows

    # With unsaved layout edits, Layout metadata row is omitted in both paths.
    desk.show()
    changed_sync = desk.export()
    changed_prep = desk.prepare_export()()
    assert changed_sync == changed_prep
    changed_rows = list(csv.reader(io.StringIO(changed_sync[1])))
    assert not any(row and row[0] == "Layout" for row in changed_rows)

    # CLOSES report parity without needing desk.table.
    _insert_day_close(till, NOON.astimezone().isoformat(timespec="seconds"), expected=1000, counted=995)
    desk.choose_report("closes")
    assert desk.table is None
    assert desk.export() == desk.prepare_export()()


def test_payout_and_voucher_sql_summaries_and_pages_match_full_python_tables(
    till: Till, desk: ReportDesk, clock: Clock
) -> None:
    from napos.domain.reports import voucher_table
    from napos.services.reports import ROWS

    service = PayoutService(till, 5)
    pickers = service.put_kind(PayeeKind(0, "Pickers"))
    suppliers = service.put_kind(PayeeKind(0, "Suppliers"))

    # Create 12 distinct payees including Unicode names, casefold ties, renames, and zero-net reversals.
    sam_first = service.put_payee(Payee(0, pickers, "sam"))
    emile_upper = service.put_payee(Payee(0, suppliers, "Émile"))
    emile_lower = service.put_payee(Payee(0, pickers, "emile"))
    alex_id = service.put_payee(Payee(0, pickers, "Alex Old"))
    zeroed_id = service.put_payee(Payee(0, suppliers, "Zeroed"))
    worker_ids = [
        service.put_payee(Payee(0, pickers if i % 2 == 0 else suppliers, f"Worker {i:02d}")) for i in range(6)
    ]

    # Record payouts (> 1 page of 9), including a casefold tie between two distinct payee_ids.
    p_sam1 = service.pay("p0", Order(sam_first, 1000, CASH), "Alex", "1234", 0.0)[0]
    assert p_sam1
    assert service.pay("p1", Order(alex_id, 1003, CASH), "Alex", "1234", 0.0)[0]
    # Rename sam_first (without paying under the new name) so another payee can be created as "SAM" in Pickers.
    service.put_payee(Payee(sam_first, pickers, "sam-archived"))
    sam_second = service.put_payee(Payee(0, pickers, "SAM"))
    assert service.pay("p2", Order(sam_second, 500, OTHER), "Alex", "1234", 0.0)[0]
    p_zero = service.pay("p3", Order(zeroed_id, 750, CASH), "Alex", "1234", 0.0)[0]
    assert p_zero
    assert service.reverse("p3-undo", p_zero.id, "Alex", "Mistake", "1234", 0.0)[0]
    # Rename Alex Old -> Alex New with a new kind, then pay again so latest (name, kind) wins.
    service.put_payee(Payee(alex_id, suppliers, "Alex New"))
    assert service.pay("p4", Order(alex_id, 2000, OTHER), "Alex", "1234", 0.0)[0]
    for idx, pid in enumerate((emile_upper, emile_lower, *worker_ids), start=6):
        assert service.pay(
            f"p{idx}", Order(pid, 1003 + idx * 10, CASH if idx % 2 == 0 else OTHER), "Alex", "1234", 0.0
        )[0]
    assert service.pay("p-extra", Order(emile_upper, 300, OTHER), "Alex", "1234", 0.0)[0]

    # Seed 14 voucher entries (11 sales + 3 refunds, > 1 page of 9) across two methods.
    meal = OtherMethod("meal", "Meal card", restricted=True, same_form=True)
    till.put_method(meal)
    till.put_product(replace(till.products["bread"], eligible=frozenset({"Voucher", "meal"})))
    sale_ids: list[int] = []
    for i in range(11):
        clock.at = NOON + timedelta(minutes=i)
        sale = new_sale(till, "bread", "bread")
        if i % 3 == 0:
            sale.pay_other("meal", 650)
            sale.pay_cash(sale.cash_due)
        else:
            sale.pay_other("Voucher", 1000)
            sale.pay_cash(sale.cash_due)
        sale_ids.append(ring(till, f"vs{i}", sale))
    for i, sid in enumerate(sale_ids[:3]):
        clock.at = NOON + timedelta(minutes=20 + i)
        give_back(till, f"vr{i}", sid, [1000])

    store = ReportStore(till.store)
    reach = Reach()

    # 1) Payouts by payee: full & paged parity + clamping + byte-identical CSV export.
    expected_payee = payout_table("payee", store.payouts(reach), lambda at: datetime.fromisoformat(at).astimezone())
    assert len(expected_payee.rows) > ROWS
    desk.change()
    desk.choose_report("payouts")
    desk.choose_group("payee")
    desk.choose_period("close")
    desk.show()
    assert desk.table is not None
    assert len(desk.table.rows) == ROWS
    assert desk.table.total == expected_payee.total
    assert desk.table.lines == expected_payee.lines
    v0 = desk.view()
    assert v0["page"] == 0 and v0["pages"] == 2 and len(v0["rows"]) == ROWS
    collected_payee_rows = list(desk.table.rows)
    desk.turn(1)
    assert desk.view()["page"] == 1
    collected_payee_rows.extend(desk.table.rows)
    assert tuple(collected_payee_rows) == expected_payee.rows
    desk.turn(10)  # clamped at last page
    assert desk.view()["page"] == 1
    desk.turn(-10)  # clamped at page 0
    assert desk.view()["page"] == 0
    # Export from page 1 must match full expected_payee CSV byte-for-byte.
    desk.turn(1)
    _, payee_csv = desk.export()
    expected_about = [
        ("Report", expected_payee.title),
        ("Period", desk.label),
        ("Made", f"{clock.at:%Y-%m-%d %H:%M}"),
        ("Demo", desk._demo_note()),
    ]
    assert payee_csv == export_csv(expected_payee, expected_about)

    # 2) Every payout: full & paged parity + byte-identical CSV export.
    expected_every = payout_table("payout", store.payouts(reach), lambda at: datetime.fromisoformat(at).astimezone())
    assert len(expected_every.rows) > ROWS
    desk.change()
    desk.choose_group("payout")
    desk.show()
    assert desk.table is not None
    assert len(desk.table.rows) == ROWS
    assert desk.table.total == expected_every.total
    assert desk.table.lines == expected_every.lines
    collected_every_rows = list(desk.table.rows)
    desk.turn(1)
    collected_every_rows.extend(desk.table.rows)
    assert tuple(collected_every_rows) == expected_every.rows
    _, every_csv = desk.export()
    expected_every_about = [
        ("Report", expected_every.title),
        ("Period", desk.label),
        ("Made", f"{clock.at:%Y-%m-%d %H:%M}"),
        ("Demo", desk._demo_note()),
    ]
    assert every_csv == export_csv(expected_every, expected_every_about)

    # 3) Voucher claim sheet: full & paged parity + byte-identical CSV export.
    expected_vouchers = voucher_table(store.vouchers(reach), till.method_name)
    assert len(expected_vouchers.rows) > ROWS
    desk.change()
    desk.choose_report("vouchers")
    desk.choose_period("close")
    desk.show()
    assert desk.table is not None
    assert len(desk.table.rows) == ROWS
    assert desk.table.total == expected_vouchers.total
    assert desk.table.lines == expected_vouchers.lines
    collected_voucher_rows = list(desk.table.rows)
    desk.turn(1)
    collected_voucher_rows.extend(desk.table.rows)
    assert tuple(collected_voucher_rows) == expected_vouchers.rows
    _, voucher_csv = desk.export()
    expected_voucher_about = [
        ("Report", expected_vouchers.title),
        ("Period", desk.label),
        ("Made", f"{clock.at:%Y-%m-%d %H:%M}"),
    ]
    assert voucher_csv == export_csv(expected_vouchers, expected_voucher_about)


def test_paged_payout_and_voucher_exports_use_readonly_store_off_thread(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from napos.domain.reports import voucher_table
    from napos.services.reports import ROWS

    till, _ = open_past_setup(tmp_path)
    try:
        assert till.backups is not None
        till.keep([till.admins()[0].__class__("Admin", True, hash_passcode("1234"))])
        clock = Clock()
        till.store.clock = clock
        service = PayoutService(till, 5)
        kind = service.put_kind(PayeeKind(0, "Pickers"))
        for i in range(12):
            pid = service.put_payee(Payee(0, kind, f"Payee {i:02d}"))
            assert service.pay(f"p{i}", Order(pid, 1003 + i * 5, CASH), "Alex", "1234", 0.0)[0]
        for i in range(11):
            sale = new_sale(till, "bread", "bread")
            sale.pay_other("Voucher", 1000)
            sale.pay_cash(sale.cash_due)
            ring(till, f"s{i}", sale)

        desk = ReportDesk(till, lambda: clock.at, till.method_name)
        store = ReportStore(till.store)
        reach = Reach()

        for report, group, expected_table in (
            (
                "payouts",
                "payee",
                payout_table("payee", store.payouts(reach), lambda at: datetime.fromisoformat(at).astimezone()),
            ),
            (
                "payouts",
                "payout",
                payout_table("payout", store.payouts(reach), lambda at: datetime.fromisoformat(at).astimezone()),
            ),
            ("vouchers", "payment", voucher_table(store.vouchers(reach), till.method_name)),
        ):
            desk.change()
            desk.choose_report(report)
            desk.choose_group(group)
            desk.choose_period("close")
            desk.show()
            assert desk.table is not None and len(desk.table.rows) == ROWS
            desk.turn(1)  # export must include all rows even when viewing page 1
            build = desk.prepare_export()
            with ThreadPoolExecutor(max_workers=1) as pool:
                _, exported_csv = pool.submit(build).result(timeout=10)
            expected_about = [
                ("Report", expected_table.title),
                ("Period", desk.label),
                ("Made", f"{clock.at:%Y-%m-%d %H:%M}"),
            ]
            assert exported_csv == export_csv(expected_table, expected_about)
    finally:
        till.close()


def test_report_payout_and_voucher_query_plans_omit_correlated_subqueries(till: Till) -> None:
    spy = _PlanSpy(till.store.db)
    reports = ReportStore(till.store)
    reports.db = spy

    start = int(NOON.replace(hour=0, minute=0, second=0).timestamp())
    reaches = (Reach(seconds=(start, start + 86400)), Reach())
    for reach in reaches:
        reports.payout_summary(reach)
        reports.payouts_by_payee(reach, limit=9, offset=0)
        reports.payouts(reach, limit=9, offset=0)
        reports.voucher_summary(reach)
        reports.vouchers(reach, limit=9, offset=0)

    all_lines = [line for _, lines in spy.plans for line in lines]
    joined = "\n".join(all_lines)
    assert not any("CORRELATED" in line for line in all_lines), joined
    for sql, lines in spy.plans:
        for alias in ("p", "s", "m", "r", "latest"):
            assert not any(line == f"SCAN {alias}" or line.startswith(f"SCAN {alias} ") for line in lines), (sql, lines)
        if ">= ? AND CAST(strftime" in sql:
            for table in ("payout", "sale", "refund"):
                if f"FROM {table} " in sql:
                    assert any(f"{table}_by_epoch" in line for line in lines), (sql, lines)


def test_paged_voucher_snapshot_excludes_later_sales(till: Till) -> None:
    reports = ReportStore(till.store)
    reaches = [reports.paged_reach(Reach()), reports.paged_reach(Reach(seconds=(0, 2**40)))]
    sale = new_sale(till, "bread", "bread")
    sale.pay_other("Voucher", 1000)
    sale.pay_cash(sale.cash_due)
    till.complete("later", "Alex", sale)
    assert reports.vouchers(Reach())
    for reach in reaches:
        assert reports.vouchers(reach) == []
        assert reports.voucher_summary(reach).count == 0


def test_large_payout_and_voucher_reports_bound_rows_and_memory(till: Till) -> None:
    import tracemalloc

    from napos.services.reports import ROWS

    db = till.store.db
    base = datetime(2026, 1, 2, 8, 0, tzinfo=UTC)
    db.execute("BEGIN")
    db.execute("INSERT INTO payee_kind (id, name, brings_stock, active) VALUES (1, 'Pickers', 0, 1)")
    for i in range(1, 51):
        db.execute("INSERT INTO payee (id, kind_id, name, active) VALUES (?, 1, ?, 1)", (i, f"Payee {i:03d}"))
    for i in range(1, 5001):
        at = (base + timedelta(seconds=i * 60)).isoformat(timespec="seconds")
        pid = (i % 50) + 1
        db.execute(
            "INSERT INTO payout (id, request, at, payee_id, payee, kind, rate, unit, quantity, amount, paid,"
            " source, note, clerk, authorised_by, reverses)"
            " VALUES (?, ?, ?, ?, ?, 'Pickers', NULL, '', NULL, 1003, 1005, 'cash', '', 'Alex', 'Admin', NULL)",
            (i, f"p{i}", at, pid, f"Payee {pid:03d}"),
        )
    for i in range(1, 4501):
        at = (base + timedelta(seconds=i * 60)).isoformat(timespec="seconds")
        db.execute(
            "INSERT INTO sale (id, checkout, at, clerk, total, rounding) VALUES (?, ?, ?, 'Alex', 1000, 0)",
            (i, f"c{i}", at),
        )
        db.execute(
            "INSERT INTO payment (sale_id, position, method, applied, received, vouchers, denomination,"
            " restricted, same_form, gives_change) VALUES (?, 0, 'Voucher', 1000, 1000, 2, 500, 1, 1, 0)",
            (i,),
        )
    for i in range(1, 501):
        at = (base + timedelta(seconds=i * 300 + 30)).isoformat(timespec="seconds")
        db.execute(
            "INSERT INTO refund (id, request, sale_id, at, clerk, reason, money, money_paid, handover)"
            " VALUES (?, ?, ?, ?, 'Alex', 'Back', 0, 0, 'none')",
            (i, f"r{i}", i, at),
        )
        db.execute(
            "INSERT INTO refund_method (refund_id, method, held, amount, vouchers, forfeited, given_by, payment)"
            " VALUES (?, 'Voucher', 1, 500, 1, 0, '', 0)",
            (i,),
        )
    db.execute("COMMIT")

    desk = ReportDesk(till, lambda: datetime(2026, 6, 1, 12, 0), till.method_name)
    for report, group, expected_pages in (
        ("payouts", "payee", (50 - 1) // ROWS + 1),
        ("payouts", "payout", (5000 - 1) // ROWS + 1),
        ("vouchers", "payment", (5000 - 1) // ROWS + 1),
    ):
        desk.change()
        desk.choose_report(report)
        desk.choose_group(group)
        desk.choose_period("dates")
        desk.first = date(2026, 1, 1)
        desk.last = date(2026, 2, 1)
        tracemalloc.start()
        desk.show()
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        assert desk.table is not None
        assert len(desk.table.rows) == ROWS
        assert desk.view()["pages"] == expected_pages
        assert peak_bytes < 1024 * 1024, (report, group, peak_bytes)

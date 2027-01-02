"""One visit to the Reports screen: choose what to show, save layouts, look at it and export it. No Qt."""

from __future__ import annotations

import calendar
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from ..data.reports import AuditRecord, AuditSummary, CloseRecord, Reach, ReportStore, local
from ..domain.money import money
from ..domain.payouts import NAME_LENGTH, Period, tidy
from ..domain.reports import (
    AUDIT,
    BY_METHOD,
    CLOSES,
    COLUMNS,
    DATES,
    DEFAULT_COLUMNS,
    GROUPS,
    PAYOUTS,
    PERIODS,
    SALES,
    SINCE_CLOSE,
    VOUCHERS,
    Column,
    Layout,
    Table,
    audit_amount_kind,
    audit_authorised_by,
    audit_detail,
    audit_event_label,
    audit_signed_amount,
    audit_table,
    calendar_period,
    closes_table,
    columns_for,
    dates,
    every_payout_rows,
    every_payout_table,
    export_csv,
    payout_by_payee_rows,
    payout_by_payee_table,
    payout_table,
    sales_table,
    shown,
    step_month,
    voucher_rows,
    voucher_table,
    voucher_table_from_summary,
)
from .day_close import DEMO_PAYOUTS, DEMO_SALES
from .till import Till, writing

ROWS = 9  # report rows on one page
CLOSES_ROWS = 7  # day-close history rows on one page
CLOSES_DATE_PRESETS = ("all", "today", "7d", "30d")
AUDIT_ROWS = 6  # audit log rows on one page (two-line rows)
AUDIT_DATE_PRESETS = ("all", "today", "7d", "30d")
AUDIT_EVENT_TYPES = ("all", "drawer", "reversals", "corrections")
LINES = 8  # amounts under the total at once
LAYOUTS = 5  # saved layouts on one page
EARLIEST = date(2000, 1, 1)


class ReportDesk:
    """What is chosen on the screen, and the report made from it. Nothing here changes a sale."""

    def __init__(self, till: Till, now: Callable[[], datetime], method_name: Callable[[str], str] = str) -> None:
        self.till = till
        self.now = now
        self.method_name = method_name
        self.book = ReportStore(till.store)
        self.layouts = self.book.layouts()
        self.report = SALES
        self._new(SALES)

    def _new(self, report: str) -> None:
        self.report = report
        self.group = next(iter(GROUPS[report]))
        self.columns = set(DEFAULT_COLUMNS)
        self.period = "today"
        self.first = self.last = self.now().date()
        self.calendar_which = ""  # "", "first" or "last" while the inline month grid is open
        self.calendar_month = date(self.first.year, self.first.month, 1)
        self.back = 0  # with "since the last close": how many closed days before that
        self.picked = 0  # the saved layout this started from
        self.removing = False
        self.page = 0
        self.line_page = 0
        self.layout_page = 0
        self.table: Table | None = None  # the report on screen, once it is made
        self._paged_total_rows: int | None = None  # total rows across pages when self.table holds only the active page
        self._voucher_names: dict[str, str] = {}
        self._report_reach: Reach | None = None  # ledger reach for the active report
        self.close_records: list[CloseRecord] = []  # visible page of recorded closes when report == CLOSES
        self.closes_count = 0
        self.closes_net_variance = 0
        self.closes_date_preset = "all"
        self.closes_variance_only = False
        self.audit_records: list[AuditRecord] = []
        self.audit_summary = AuditSummary(0, 0, 0, 0)
        self.audit_clerks: list[str] = []
        self.audit_date_preset = "all"
        self.audit_event_type = "all"
        self.audit_clerk = ""
        self._audit_bounds: tuple[int, int] | None = None
        self.label = ""
        self.file_name = ""  # for the report on screen, before a number is added to keep apart from another

    @property
    def can_export(self) -> bool:
        return self.report in (CLOSES, AUDIT) or self.table is not None

    # ----- choosing -----

    def choose_report(self, report: str) -> None:
        if report == CLOSES:
            self.report = CLOSES
            self.table = None
            self._paged_total_rows = None
            self._report_reach = None
            self.picked, self.removing = 0, False
            self.page, self.line_page = 0, 0
            self.closes_date_preset = "all"
            self.closes_variance_only = False
            self._audit_bounds = None
            self.refresh_closes()
        elif report == AUDIT:
            self.report = AUDIT
            self.table = None
            self._paged_total_rows = None
            self._report_reach = None
            self.picked, self.removing = 0, False
            self.page, self.line_page = 0, 0
            self.audit_date_preset = "all"
            self.audit_event_type = "all"
            self.audit_clerk = ""
            self.refresh_audit()
        elif report in GROUPS:
            self._new(report)

    def _preset_period(self, preset: str, today: date | None = None) -> Period | None:
        day = self.now().date() if today is None else today
        if preset == "today":
            return dates(day, day)
        if preset == "7d":
            return dates(day - timedelta(days=6), day)
        if preset == "30d":
            return dates(day - timedelta(days=29), day)
        return None

    def _preset_seconds(self, preset: str, today: date | None = None) -> tuple[int, int] | None:
        chosen = self._preset_period(preset, today)
        return None if chosen is None else chosen.bounds()

    def _closes_seconds(self) -> tuple[int, int] | None:
        return self._preset_seconds(self.closes_date_preset)

    def refresh_closes(self) -> None:
        """Load the current page and summary of day_close history newest first."""
        self._apply_closes_filters()

    def _apply_closes_filters(self) -> None:
        seconds = self._closes_seconds()
        self.closes_count, self.closes_net_variance = self.book.close_summary(
            seconds=seconds,
            variance_only=self.closes_variance_only,
        )
        self.page = min(self.page, _pages(self.closes_count, CLOSES_ROWS) - 1)
        if self.closes_count:
            self.close_records = self.book.close_history(
                seconds=seconds,
                variance_only=self.closes_variance_only,
                limit=CLOSES_ROWS,
                offset=self.page * CLOSES_ROWS,
            )
        else:
            self.close_records = []
        self.table = None
        preset_labels = {
            "all": "All recorded day closes, newest first",
            "today": "Today",
            "7d": "Last 7 days",
            "30d": "Last 30 days",
        }
        label = preset_labels[self.closes_date_preset]
        if self.closes_variance_only:
            label = (
                f"{label} \u00b7 variance only" if self.closes_date_preset != "all" else "Variance only, newest first"
            )
        self.label = label
        self.file_name = f"day-closes-{self.now():%Y-%m-%d}.csv"

    def set_closes_date_preset(self, preset: str) -> None:
        if self.report == CLOSES and preset in CLOSES_DATE_PRESETS:
            self.closes_date_preset = preset
            self.page = 0
            self._apply_closes_filters()

    def toggle_closes_variance_only(self) -> None:
        if self.report == CLOSES:
            self.closes_variance_only = not self.closes_variance_only
            self.page = 0
            self._apply_closes_filters()

    def reset_closes_filters(self) -> None:
        if self.report == CLOSES:
            self.closes_date_preset = "all"
            self.closes_variance_only = False
            self.page = 0
            self._apply_closes_filters()

    def refresh_audit(self) -> None:
        """Load the current page, clerk choices, and summary of audit events newest first."""
        self.audit_clerks = self.book.audit_clerks()
        if self.audit_clerk and self.audit_clerk not in self.audit_clerks:
            self.audit_clerk = ""
        self._apply_audit_filters()

    def _apply_audit_filters(self) -> None:
        today = self.now().date()
        chosen = self._preset_period(self.audit_date_preset, today)
        seconds = None if chosen is None else chosen.bounds()
        self._audit_bounds = seconds
        self.audit_summary = self.book.audit_summary(
            seconds=seconds,
            event_type=self.audit_event_type,
            clerk=self.audit_clerk,
        )
        self.page = min(self.page, _pages(self.audit_summary.count, AUDIT_ROWS) - 1)
        if self.audit_summary.count:
            self.audit_records = self.book.audit_events(
                seconds=seconds,
                event_type=self.audit_event_type,
                clerk=self.audit_clerk,
                limit=AUDIT_ROWS,
                offset=self.page * AUDIT_ROWS,
            )
        else:
            self.audit_records = []
        self.table = None
        preset_labels = {
            "all": "All recorded audit events, newest first",
            "today": "Today",
            "7d": "Last 7 days",
            "30d": "Last 30 days",
        }
        type_labels = {
            "drawer": "Drawer",
            "reversals": "Reversals",
            "corrections": "Corrections",
        }
        period_label = preset_labels[self.audit_date_preset]
        if chosen is not None:
            period_label = f"{period_label}: {chosen.label}"
        parts = [period_label]
        if self.audit_event_type != "all":
            parts.append(type_labels[self.audit_event_type])
        if self.audit_clerk:
            parts.append(f"Clerk: {self.audit_clerk}")
        self.label = " \u00b7 ".join(parts)
        self.file_name = f"audit-log-{today:%Y-%m-%d}.csv"

    def set_audit_date_preset(self, preset: str) -> None:
        if self.report == AUDIT and preset in AUDIT_DATE_PRESETS:
            self.audit_date_preset = preset
            self.page = 0
            self._apply_audit_filters()

    def set_audit_event_type(self, event_type: str) -> None:
        if self.report == AUDIT and event_type in AUDIT_EVENT_TYPES:
            self.audit_event_type = event_type
            self.page = 0
            self._apply_audit_filters()

    def cycle_audit_clerk(self) -> None:
        if self.report != AUDIT:
            return
        self.audit_clerks = self.book.audit_clerks()
        if not self.audit_clerks:
            self.audit_clerk = ""
        elif not self.audit_clerk or self.audit_clerk not in self.audit_clerks:
            self.audit_clerk = self.audit_clerks[0]
        else:
            idx = self.audit_clerks.index(self.audit_clerk) + 1
            self.audit_clerk = self.audit_clerks[idx] if idx < len(self.audit_clerks) else ""
        self.page = 0
        self._apply_audit_filters()

    def reset_audit_filters(self) -> None:
        if self.report == AUDIT:
            self.audit_date_preset = "all"
            self.audit_event_type = "all"
            self.audit_clerk = ""
            self.page = 0
            self._apply_audit_filters()

    def choose_period(self, name: str) -> None:
        if self.report not in (CLOSES, AUDIT) and name in PERIODS and self.table is None:
            self.period, self.back, self.removing, self.calendar_which = name, 0, False, ""

    def open_calendar(self, which: str) -> None:
        """Open the inline month grid for picking either the first or last custom date."""
        if (
            self.report in (CLOSES, AUDIT)
            or self.period != DATES
            or self.table is not None
            or which not in ("first", "last")
        ):
            return
        target = self.first if which == "first" else self.last
        self.calendar_which = which
        self.calendar_month = date(target.year, target.month, 1)
        self.removing = False

    def close_calendar(self) -> None:
        self.calendar_which = ""

    def calendar_step_month(self, by: int) -> None:
        """Move the displayed calendar month, clamped between EARLIEST and today's month."""
        if self.report in (CLOSES, AUDIT) or self.period != DATES or self.table is not None or not self.calendar_which:
            return
        today = self.now().date()
        earliest_month = date(EARLIEST.year, EARLIEST.month, 1)
        latest_month = date(today.year, today.month, 1)
        moved = step_month(self.calendar_month, by)
        self.calendar_month = max(earliest_month, min(date(moved.year, moved.month, 1), latest_month))

    def pick_date(self, chosen: date | str) -> None:
        """Pick one day from the calendar grid, clamping the opposite bound if crossed."""
        if self.report in (CLOSES, AUDIT) or self.period != DATES or self.table is not None or not self.calendar_which:
            return
        if isinstance(chosen, str):
            try:
                day = date.fromisoformat(chosen)
            except ValueError:
                return
        else:
            day = chosen
        today = self.now().date()
        if day < EARLIEST or day > today:
            return
        if self.calendar_which == "first":
            self.first, self.last = day, max(day, self.last)
        else:
            self.first, self.last = min(self.first, day), day
        self.calendar_which, self.removing = "", False

    def pick_today(self) -> None:
        """One-tap shortcut to pick today for the active calendar bound."""
        self.pick_date(self.now().date())

    def look_back(self, by: int) -> None:
        """Go through the days that were closed, one close at a time."""
        if self.report not in (CLOSES, AUDIT) and self.period == SINCE_CLOSE and self.table is None:
            self.back = max(0, min(self.back + by, self.book.closes()))

    def choose_group(self, group: str) -> None:
        if self.report not in (CLOSES, AUDIT) and group in GROUPS[self.report] and self.table is None:
            self.group, self.removing = group, False
            if self.report == SALES and not self.columns & set(columns_for(group)):
                self.columns |= set(columns_for(group))  # none of those chosen goes with these rows

    def toggle_column(self, column: str) -> str:
        offered = columns_for(self.group)
        if self.report != SALES or column not in offered or self.table is not None:
            return ""
        self.removing = False
        if self.columns & set(offered) == {column}:
            return "A report needs at least one column."
        self.columns ^= {column}
        return ""

    # ----- layouts -----

    def _layout(self) -> Layout:
        picked = self.period == DATES
        return Layout(
            self.report,
            self.group,
            tuple(column for column in COLUMNS if column in self.columns),
            self.period,
            self.first if picked else None,
            self.last if picked else None,
        )

    def _picked(self) -> Layout | None:
        return next((layout for layout in self.layouts if layout.id == self.picked), None)

    @property
    def changed(self) -> bool:
        """Whether what is chosen is no longer what the picked layout holds."""
        saved = self._picked()
        return saved is not None and replace(saved, id=0, name="") != self._layout()

    def pick_layout(self, number: int) -> None:
        if self.report in (CLOSES, AUDIT) or self.table is not None:
            return
        saved = next((layout for layout in self.layouts if layout.id == number), None)
        if saved is None or saved.report != self.report:
            return
        self.group, self.columns, self.period, self.back = saved.group, set(saved.columns), saved.period, 0
        self.first, self.last = saved.first or self.first, saved.last or self.last
        self.picked, self.removing, self.calendar_which = saved.id, False, ""

    def save_as(self, name: str) -> str:
        """Save what is chosen as a new layout. Says what is wrong with the name, if anything."""
        name = tidy(name)
        if not name:
            return "Type a name."
        if len(name) > NAME_LENGTH:
            return f"Use {NAME_LENGTH} letters or fewer."
        if any(o.name.casefold() == name.casefold() and o.report == self.report for o in self.layouts):
            return f"There is already a layout called {name}."
        with writing():
            self.picked = self.book.put_layout(replace(self._layout(), name=name))
        self.layouts = self.book.layouts()
        self.layout_page = [o.id for o in self._mine()].index(self.picked) // LAYOUTS
        return ""

    def save_changes(self) -> None:
        saved = self._picked()
        if saved is not None:
            with writing():
                self.book.put_layout(replace(self._layout(), id=saved.id, name=saved.name))
            self.layouts = self.book.layouts()

    def ask_remove(self) -> None:
        self.removing = self._picked() is not None

    def keep_layout(self) -> None:
        self.removing = False

    def remove_layout(self) -> None:
        if self.removing and self.picked:
            with writing():
                self.book.remove_layout(self.picked)
            self.layouts = self.book.layouts()
            self.picked, self.removing = 0, False

    def _mine(self) -> list[Layout]:
        return [layout for layout in self.layouts if layout.report == self.report]

    # ----- the report -----

    def _reach(self) -> tuple[Reach, str, str]:
        """Which records to read, what those days are called, and the same for a file's name."""
        if self.period == SINCE_CLOSE:
            reach = self.book.between_closes(self.back)
            after, upto = reach.after.at, reach.upto.at if reach.upto else ""
            since = f"since the close on {_moment(after)}" if after else "since the first sale"
            if upto:
                return reach, f"Closed {_moment(upto)}, {since}", f"closed-{local(upto):%Y-%m-%d-%H%M}"
            return reach, since[:1].upper() + since[1:], f"since-close-{self.now():%Y-%m-%d}"
        days = dates(self.first, self.last) if self.period == DATES else calendar_period(self.period, self.now().date())
        named = "" if self.period == DATES else f"{PERIODS[self.period]}: "
        until = "" if days.first == days.last else f"-to-{days.last.isoformat()}"
        return Reach(days.bounds()), named + days.label, days.first.isoformat() + until

    def show(self) -> None:
        """Make the report from what is saved now."""
        if self.report in (CLOSES, AUDIT):
            return
        try:
            self._make()
        except sqlcipher.Error as error:
            raise ValueError(f"The report could not be made: {error}") from error

    def _make(self) -> None:
        reach, self.label, when = self._reach()
        if self.report != SALES:
            reach = self.book.paged_reach(reach)
        paged_total: int | None = None
        if self.report == SALES:
            table = sales_table(
                self.group, self._layout().columns, self.book.entries(reach), self.book.payments(reach),
                self.method_name,
            )  # fmt: skip
        elif self.report == VOUCHERS:
            summary = self.book.voucher_summary(reach)
            entries = self.book.vouchers(reach, limit=ROWS, offset=0) if summary.count else []
            names = {k.method: self.method_name(k.method) for k in summary.kinds}
            kinds = tuple((k.method, k.each, k.vouchers, k.face) for k in summary.kinds)
            table = voucher_table_from_summary(
                entries, summary.vouchers, summary.face, summary.used, kinds, names.__getitem__
            )
            self._voucher_names = names
            paged_total = summary.count
        else:
            payout_summary = self.book.payout_summary(reach)
            if self.group == "payee":
                payees = self.book.payouts_by_payee(reach, limit=ROWS, offset=0) if payout_summary.payee_count else []
                table = payout_by_payee_table(
                    payees, payout_summary.cash, payout_summary.other, payout_summary.rounding
                )
                paged_total = payout_summary.payee_count
            else:
                payouts = self.book.payouts(reach, limit=ROWS, offset=0) if payout_summary.payout_count else []
                table = every_payout_table(
                    payouts, payout_summary.cash, payout_summary.other, payout_summary.rounding, local
                )
                paged_total = payout_summary.payout_count
        self.table, self.page, self.line_page, self.removing, self.calendar_which = table, 0, 0, False, ""
        self._paged_total_rows = paged_total
        self._report_reach = reach
        self.file_name = f"{re.sub(r'[^a-z]+', '-', table.title.lower())}-{when}.csv"

    def change(self) -> None:
        """Back from the report to what it was made from."""
        self.table = None
        self._paged_total_rows = None
        self._report_reach = None

    def _load_page_rows(self, page: int) -> tuple[tuple[Any, ...], ...]:
        assert self._report_reach is not None
        offset = page * ROWS
        if self.report == VOUCHERS:
            return voucher_rows(
                self.book.vouchers(self._report_reach, limit=ROWS, offset=offset), self._voucher_names.__getitem__
            )
        if self.group == "payee":
            return payout_by_payee_rows(self.book.payouts_by_payee(self._report_reach, limit=ROWS, offset=offset))
        return every_payout_rows(self.book.payouts(self._report_reach, limit=ROWS, offset=offset), local)

    def turn(self, by: int) -> None:
        if self.report == CLOSES:
            new_page = max(0, min(self.page + by, _pages(self.closes_count, CLOSES_ROWS) - 1))
            if new_page != self.page:
                self.page = new_page
                self.close_records = self.book.close_history(
                    seconds=self._closes_seconds(),
                    variance_only=self.closes_variance_only,
                    limit=CLOSES_ROWS,
                    offset=self.page * CLOSES_ROWS,
                )
        elif self.report == AUDIT:
            new_page = max(0, min(self.page + by, _pages(self.audit_summary.count, AUDIT_ROWS) - 1))
            if new_page != self.page:
                self.page = new_page
                self.audit_records = self.book.audit_events(
                    seconds=self._audit_bounds,
                    event_type=self.audit_event_type,
                    clerk=self.audit_clerk,
                    limit=AUDIT_ROWS,
                    offset=self.page * AUDIT_ROWS,
                )
        elif self.table is None:
            self.layout_page = max(0, min(self.layout_page + by, _pages(len(self._mine()), LAYOUTS) - 1))
        elif self._paged_total_rows is not None:
            new_page = max(0, min(self.page + by, _pages(self._paged_total_rows, ROWS) - 1))
            if new_page != self.page:
                try:
                    rows = self._load_page_rows(new_page)
                except sqlcipher.Error as error:
                    raise ValueError(f"The page could not be loaded: {error}") from error
                self.table = replace(self.table, rows=rows)
                self.page = new_page
        else:
            self.page = max(0, min(self.page + by, _pages(len(self.table.rows), ROWS) - 1))

    def more_lines(self) -> None:
        """The next amounts under the total, and after the last of them the first again."""
        if self.table is not None:
            self.line_page = (self.line_page + 1) % _pages(len(self.table.lines), LINES)

    @staticmethod
    def _closes_table_from(records: list[CloseRecord]) -> Table:
        raw = [
            (
                r.id,
                r.at,
                r.closed_by,
                r.opening_float,
                r.cash_sales,
                r.cash_refunds,
                r.top_ups,
                r.drops,
                r.payouts,
                r.invoice_cash,
                r.expected,
                r.counted,
                r.cash_corrections,
            )
            for r in records
        ]
        return closes_table(raw, local)

    @staticmethod
    def _audit_table_from(records: list[AuditRecord], method_name: Callable[[str], str]) -> Table:
        raw = [
            (
                r.at,
                r.category,
                r.kind,
                r.clerk,
                r.authorised_by,
                r.amount,
                r.reason,
                r.method,
                r.sale_id,
                r.old_method,
                r.old_amount,
                r.new_method,
                r.new_amount,
                r.reference,
            )
            for r in records
        ]
        return audit_table(raw, local, method_name)

    def export(self) -> tuple[str, str]:
        return self.prepare_export()()

    def prepare_export(self) -> Callable[[], tuple[str, str]]:
        """Validate readiness, snapshot metadata on the UI thread, and return a worker callable to build the CSV."""
        if self.report not in (CLOSES, AUDIT) and self.table is None:
            raise ValueError("there is no report to export")
        file_name = self.file_name
        label = self.label
        made = f"{self.now():%Y-%m-%d %H:%M}"
        saved = self._picked()
        layout_name = saved.name if saved and not self.changed else ""
        demo_note = self._demo_note()

        def build_about(title: str) -> list[tuple[str, str]]:
            about = [("Report", title), ("Period", label), ("Made", made)]
            if layout_name:
                about.append(("Layout", layout_name))
            if demo_note:
                about.append(("Demo", demo_note))
            return about

        if self.report == CLOSES:
            seconds = self._closes_seconds()
            variance_only = self.closes_variance_only
            till = self.till
            records_snapshot: list[CloseRecord] | None = (
                self.book.close_history(seconds=seconds, variance_only=variance_only) if till.backups is None else None
            )

            def build_closes() -> tuple[str, str]:
                if records_snapshot is not None:
                    records = records_snapshot
                else:
                    with till.open_readonly_store() as store:
                        records = ReportStore(store).close_history(
                            seconds=seconds,
                            variance_only=variance_only,
                        )
                table = self._closes_table_from(records)
                return file_name, export_csv(table, build_about(table.title))

            return build_closes

        if self.report == AUDIT:
            seconds = self._audit_bounds
            event_type = self.audit_event_type
            clerk = self.audit_clerk
            till = self.till
            method_names = {key: self.method_name(key) for key in till.others}

            def resolve_method(key: str) -> str:
                return method_names.get(key, key)

            audit_snapshot: list[AuditRecord] | None = (
                self.book.audit_events(seconds=seconds, event_type=event_type, clerk=clerk)
                if till.backups is None
                else None
            )

            def build_audit() -> tuple[str, str]:
                if audit_snapshot is not None:
                    records = audit_snapshot
                else:
                    with till.open_readonly_store() as store:
                        records = ReportStore(store).audit_events(
                            seconds=seconds,
                            event_type=event_type,
                            clerk=clerk,
                        )
                table = self._audit_table_from(records, resolve_method)
                return file_name, export_csv(table, build_about(table.title))

            return build_audit

        if self._paged_total_rows is not None:
            reach = self._report_reach
            assert reach is not None
            report = self.report
            group = self.group
            method_name = self._voucher_names.__getitem__
            till = self.till

            def full_table(book: ReportStore) -> Table:
                if report == VOUCHERS:
                    return voucher_table(book.vouchers(reach), method_name)
                if group == "payee":
                    summary = book.payout_summary(reach)
                    return payout_by_payee_table(
                        book.payouts_by_payee(reach), summary.cash, summary.other, summary.rounding
                    )
                return payout_table("payout", book.payouts(reach), local)

            table_snapshot: Table | None = full_table(self.book) if till.backups is None else None

            def build_paged() -> tuple[str, str]:
                if table_snapshot is not None:
                    full = table_snapshot
                else:
                    with till.open_readonly_store() as store:
                        full = full_table(ReportStore(store))
                return file_name, export_csv(full, build_about(full.title))

            return build_paged

        table = self.table
        assert table is not None
        about = build_about(table.title)

        def build_table() -> tuple[str, str]:
            return file_name, export_csv(table, about)

        return build_table

    def _demo_note(self) -> str:
        """Close day in the demo starts from made-up takings that no sale stands behind."""
        if self.till.saves or self.period != SINCE_CLOSE or self.back or self.till.day_totals().since:
            return ""
        if self.report == SALES:
            return f"Close day also counts {money(DEMO_SALES)} of made-up cash sales that the demo opens with."
        if self.report == PAYOUTS:
            return f"Close day also counts {money(DEMO_PAYOUTS)} of made-up payouts that the demo opens with."
        return ""

    # ----- what the screen reads -----

    def view(self) -> dict[str, Any]:
        if self.report == CLOSES:
            return {"report": CLOSES, "mode": "closes"} | self._closes_view()
        if self.report == AUDIT:
            return {"report": AUDIT, "mode": "audit"} | self._audit_view()
        view: dict[str, Any] = {"report": self.report, "mode": "setup" if self.table is None else "table"}
        return view | (self._setup_view() if self.table is None else self._table_view(self.table))

    def _audit_view(self) -> dict[str, Any]:
        summary = self.audit_summary
        count = summary.count
        no_sales = summary.no_sale_count
        events_text = "1 event" if count == 1 else f"{count} events"
        no_sales_text = "1 no-sale open" if no_sales == 1 else f"{no_sales} no-sale opens"
        net_drawer_text = f"+{money(summary.net_drawer)}" if summary.net_drawer > 0 else money(summary.net_drawer)
        reversals_text = money(summary.reversals_total)
        summary_line = f"{events_text} \u00b7 {no_sales_text} \u00b7 Net drawer {net_drawer_text} \u00b7 Reversals {reversals_text}"
        return {
            "rows": [
                {
                    "when": _moment(r.at),
                    "event": audit_event_label(r.kind),
                    "authorisedBy": audit_authorised_by(r.authorised_by),
                    "detail": audit_detail(
                        r.kind,
                        reason=r.reason,
                        method=r.method,
                        sale_id=r.sale_id,
                        old_method=r.old_method,
                        old_amount=r.old_amount,
                        new_method=r.new_method,
                        new_amount=r.new_amount,
                        method_name=self.method_name,
                    ),
                    "clerk": r.clerk,
                    "amount": audit_signed_amount(r.kind, r.amount),
                    "amountKind": audit_amount_kind(r.kind, r.amount),
                }
                for r in self.audit_records
            ],
            "summary": summary_line,
            "count": count,
            "noSaleCount": no_sales,
            "netDrawer": net_drawer_text,
            "reversalsTotal": reversals_text,
            "page": self.page,
            "pages": _pages(count, AUDIT_ROWS),
            "datePreset": self.audit_date_preset,
            "eventType": self.audit_event_type,
            "clerk": self.audit_clerk,
            "clerkLabel": f"Clerk: {self.audit_clerk}" if self.audit_clerk else "Clerk: All",
            "hasClerks": bool(self.audit_clerks),
            "filtered": self.audit_date_preset != "all" or self.audit_event_type != "all" or bool(self.audit_clerk),
        }

    def _closes_view(self) -> dict[str, Any]:
        net_variance = self.closes_net_variance
        count = self.closes_count
        return {
            "rows": [
                {
                    "id": r.id,
                    "when": _moment(r.at),
                    "admin": r.closed_by,
                    "expected": money(r.expected),
                    "counted": money(r.counted),
                    "difference": shown(r.difference, "variance"),
                    "hasVariance": r.difference != 0,
                }
                for r in self.close_records
            ],
            "totalLabel": f"{count} close" if count == 1 else f"{count} closes",
            "totalDifference": shown(net_variance, "variance"),
            "hasTotalVariance": net_variance != 0,
            "page": self.page,
            "pages": _pages(count, CLOSES_ROWS),
            "datePreset": self.closes_date_preset,
            "varianceOnly": self.closes_variance_only,
            "filtered": self.closes_date_preset != "all" or self.closes_variance_only,
        }

    def _setup_view(self) -> dict[str, Any]:
        mine = self._mine()
        page = min(self.layout_page, _pages(len(mine), LAYOUTS) - 1)
        picked = self._picked()
        by_method = self.report == SALES and self.group == BY_METHOD
        return {
            "periods": [{"key": key, "name": name, "on": key == self.period} for key, name in PERIODS.items()],
            "when": self._reach()[1],
            "dates": self.period == DATES,
            "first": shown(self.first, "date"),
            "last": shown(self.last, "date"),
            "calendar": self._calendar_view(),
            "closes": self.period == SINCE_CLOSE,
            "canBack": self.period == SINCE_CLOSE and self.back < self.book.closes(),
            "canForward": self.back > 0,
            "groups": [
                {"key": key, "name": name, "on": key == self.group} for key, name in GROUPS[self.report].items()
            ],
            "columns": [
                {"key": key, "name": name, "on": key in self.columns}
                for key, name in (columns_for(self.group).items() if self.report == SALES else ())
            ],
            "byMethod": by_method,
            "layouts": [
                {"id": layout.id, "name": layout.name, "on": layout.id == self.picked}
                for layout in mine[page * LAYOUTS : (page + 1) * LAYOUTS]
            ],
            "layoutPage": page,
            "layoutPages": _pages(len(mine), LAYOUTS),
            "layout": picked.name if picked else "",
            "changed": self.changed,
            "removing": self.removing,
        }

    def _calendar_view(self) -> dict[str, Any]:
        if self.period != DATES or not self.calendar_which:
            return {}
        today = self.now().date()
        earliest_month = date(EARLIEST.year, EARLIEST.month, 1)
        latest_month = date(today.year, today.month, 1)
        month = max(earliest_month, min(self.calendar_month, latest_month))
        selected_day = self.first if self.calendar_which == "first" else self.last
        cells: list[dict[str, Any]] = []
        for week in calendar.monthcalendar(month.year, month.month):
            for day_num in week:
                if day_num == 0:
                    cells.append({"day": 0, "iso": "", "enabled": False, "selected": False, "today": False})
                else:
                    day = date(month.year, month.month, day_num)
                    cells.append(
                        {
                            "day": day_num,
                            "iso": day.isoformat(),
                            "enabled": EARLIEST <= day <= today,
                            "selected": day == selected_day,
                            "today": day == today,
                        }
                    )
        return {
            "which": self.calendar_which,
            "monthLabel": f"{month:%B} {month.year}",
            "canPrev": month > earliest_month,
            "canNext": month < latest_month,
            "weekdays": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
            "cells": cells,
        }

    def _table_view(self, table: Table) -> dict[str, Any]:
        cells = [at for at, column in enumerate(table.columns) if at and column.place == "cell"]
        below = [at for at, column in enumerate(table.columns) if column.place == "below"]

        def row(record: tuple[Any, ...], whole: bool = False) -> dict[str, Any]:
            return {
                "name": shown(record[0], table.columns[0].kind),
                "below": _below(record, table.columns, below, whole),
                "cells": [shown(record[at], table.columns[at].kind) for at in cells],
            }

        if self._paged_total_rows is not None:
            visible_rows = table.rows
            total_rows = self._paged_total_rows
        else:
            visible_rows = table.rows[self.page * ROWS : (self.page + 1) * ROWS]
            total_rows = len(table.rows)

        return {
            "title": table.title,
            "when": self.label,
            "heads": [table.columns[0].title, *(table.columns[at].title for at in cells)],
            "rows": [row(record) for record in visible_rows],
            "total": row(table.total, True),
            "page": self.page,
            "pages": _pages(total_rows, ROWS),
            "lines": [
                {"label": label, "amount": money(cents)}
                for label, cents in table.lines[self.line_page * LINES : (self.line_page + 1) * LINES]
            ],
            "linePage": self.line_page,
            "linePages": _pages(len(table.lines), LINES),
            "notes": " ".join(note for note in (*table.notes, self._demo_note()) if note),
            "problem": table.problem,
        }


def _below(record: tuple[Any, ...], columns: tuple[Column, ...], places: list[int], whole: bool) -> str:
    """What stands in small print under a row's name, such as how its weight was entered."""
    parts = []
    for at in places:
        column, value = columns[at], record[at]
        if column.kind == "quantity":
            if any(value.values()):
                parts.append(f"{column.title.split()[0]} {shown(value, column.kind)}")
        elif column.kind == "money":
            if value is not None:
                parts.append(f"{column.title} {shown(value, column.kind)}")
        elif value and not whole:
            parts.append(shown(value, column.kind))
    return "   ".join(parts)


def _pages(count: int, size: int) -> int:
    return max((count - 1) // size + 1, 1)


def _moment(at: str) -> str:
    when = local(at)
    return f"{when:%b} {when.day}, {when.year}, {when:%H:%M}"

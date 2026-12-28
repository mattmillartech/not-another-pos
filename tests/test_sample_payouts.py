from pathlib import Path

import pytest

from napos import demo
from napos.__main__ import main, parse_args
from napos.data.payouts import PayoutStore
from napos.domain.payouts import PayeeKind, Rate
from napos.services.payouts import PayoutService
from napos.services.till import open_trial
from napos.ui.paying_out import add_sample_payouts


def test_sample_payouts_are_added_once_and_leave_the_drawer_alone(tmp_path: Path) -> None:
    assert parse_args(["--trial", str(tmp_path), "--sample-payouts"]).sample_payouts
    assert main(["--trial", str(tmp_path), "--sample-payouts"]) == 0
    assert main(["--trial", str(tmp_path), "--sample-payouts"]) == 0

    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        book = PayoutStore(till.store)
        assert {"Staff", "Pickers", "Inventory"} <= {kind.name for kind in book.kinds()}
        rows = till.store.db.execute("SELECT kind, source FROM payout").fetchall()
        assert len(rows) == len(demo.PAYOUTS)
        assert {"Staff", "Pickers", "Inventory"} == {kind for kind, _ in rows}
        assert "cash" not in {source for _, source in rows}
    finally:
        till.close()


def test_only_what_nothing_relies_on_is_deleted(tmp_path: Path) -> None:
    till = open_trial(tmp_path, demo.PRODUCTS, demo.TAX, demo.people())
    try:
        service = PayoutService(till, till.cash_step)
        mine = service.put_kind(PayeeKind(0, "Staff"))
        spare = service.put_kind(PayeeKind(0, "Spare"))
        rate = service.put_rate(Rate(0, "hour", 1800, mine))
        assert add_sample_payouts(till).startswith("Added")  # beside what was there
        assert add_sample_payouts(till).startswith("The sample payouts are already")

        service = PayoutService(till, till.cash_step)
        assert service.rates[rate].cents == 1800
        riley = next(p for p in service.payees.values() if p.name == "Riley")
        with pytest.raises(ValueError, match="payouts on record"):
            service.delete("payees", riley.id)
        with pytest.raises(ValueError, match="payees or rates"):
            service.delete("kinds", mine)
        service.delete("kinds", spare)
        service.delete("rates", rate)
        assert spare not in service.kinds and rate not in service.rates
    finally:
        till.close()

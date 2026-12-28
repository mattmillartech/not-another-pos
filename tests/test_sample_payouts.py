from pathlib import Path

from napos import demo
from napos.__main__ import main, parse_args
from napos.data.payouts import PayoutStore
from napos.services.till import open_trial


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

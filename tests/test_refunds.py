import random
from dataclasses import replace

import pytest

from napos.domain.money import ONE
from napos.domain.refunds import Method, Refunded, SoldLine, Tender, line_refund, plan_refund

CASH = Method("cash")
VOUCHER = Method("voucher", denomination=500, restricted=True, same_form=True)
GIFT = Method("gift", same_form=True)
ELIGIBLE = frozenset({"voucher"})


def test_full_return_of_a_line_is_exact() -> None:
    line = SoldLine(net=1000, quantity=3000)
    first = line_refund(line, 1000)
    rest = line_refund(SoldLine(1000, 3000, returned=1000, returned_amount=first), 2000)
    assert (first, rest) == (333, 667)


def test_money_first_and_one_voucher_fewer_only_when_it_gives_more_money() -> None:
    # 34.10 paid with two 5.00 vouchers and 24.10 cash; 30.10 comes back.
    lines = [SoldLine(3010, 1000, ELIGIBLE), SoldLine(400, 1000, ELIGIBLE)]
    plan = plan_refund(lines, [Tender(VOUCHER, 1000, 2), Tender(CASH, 2410)], [1000, 0])
    usual, other = plan.choices
    assert (usual.vouchers, usual.money, usual.forfeited) == (2, 2010, 0)
    assert (other.vouchers, other.money, other.forfeited) == (1, 2410, 100)


def test_vouchers_never_stay_on_goods_they_cannot_buy() -> None:
    lines = [SoldLine(3010, 1000, ELIGIBLE), SoldLine(400, 1000)]
    plan = plan_refund(lines, [Tender(VOUCHER, 1000, 2), Tender(CASH, 2410)], [1000, 0])
    assert [(c.vouchers, c.money) for c in plan.choices] == [(2, 2010)]


def test_cash_rounding_on_the_sale_is_not_taken_from_the_customer() -> None:
    plan = plan_refund([SoldLine(1197, 1000)], [Tender(CASH, 1195)], [1000], rounding=-2)
    assert plan.choices[0].money == 1197


def test_cannot_return_more_than_was_sold() -> None:
    with pytest.raises(ValueError):
        plan_refund([SoldLine(500, 1000)], [Tender(CASH, 500)], [2000])


def _random_sale(rng: random.Random) -> tuple[list[SoldLine], list[Tender]]:
    lines = [
        SoldLine(
            rng.randrange(50, 2500), rng.choice((1000, 2000, 3000)), ELIGIBLE if rng.random() < 0.6 else frozenset()
        )
        for _ in range(rng.randrange(1, 5))
    ]
    total = sum(line.net for line in lines)
    eligible = sum(line.net for line in lines if line.eligible)
    tenders: list[Tender] = []
    count = rng.randrange(0, eligible // 500 + 2) if eligible else 0
    applied = min(count * 500, eligible)
    if applied:
        tenders.append(Tender(VOUCHER, applied, count))
    due = total - applied
    if due and rng.random() < 0.25:
        gift = rng.randrange(1, due + 1)
        tenders.append(Tender(GIFT, gift))
        due -= gift
    if due:
        tenders.append(Tender(CASH, due))
    return lines, tenders


@pytest.mark.parametrize("seed", range(20))
def test_any_run_of_returns_keeps_the_rules(seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(200):
        lines, tenders = _random_sale(rng)
        cash = sum(t.applied for t in tenders if t.method == CASH)
        vouchers = sum(t.vouchers for t in tenders)
        applied = {m.key: sum(t.applied for t in tenders if t.method == m) for m in (VOUCHER, GIFT)}
        past: list[Refunded] = []
        while any(line.returned < line.quantity for line in lines):
            quantities = [rng.randrange(0, (line.quantity - line.returned) // 1000 + 1) * 1000 for line in lines]
            if not any(quantities):
                continue
            plan = plan_refund(lines, tenders, quantities, past)
            choice = rng.choice(plan.choices)
            past.append(Refunded(choice.money_parts, choice.methods))
            assert sum(p.amount for p in choice.money_parts) == choice.money
            lines = [
                SoldLine(s.net, s.quantity, s.eligible, s.returned + q, s.returned_amount + back)
                for s, q, back in zip(lines, quantities, plan.line_amounts, strict=True)
            ]
            # Everything coming back is accounted for.
            assert choice.money + sum(p.amount + p.forfeited for p in choice.methods) == plan.amount
            assert all(p.amount >= 0 and p.vouchers >= 0 and p.forfeited >= 0 for p in choice.methods)
            money_kept = cash - sum(r.money for r in past)
            assert money_kept >= 0
            back = [p for r in past for p in r.methods]
            left = {k: v - sum(p.amount + p.forfeited for p in back if p.key == k) for k, v in applied.items()}
            vouchers_left = vouchers - sum(p.vouchers for p in back)
            assert vouchers_left >= 0 and min(left.values()) >= 0
            kept = sum(s.net - s.returned_amount for s in lines)
            kept_eligible = sum(s.net - s.returned_amount for s in lines if s.eligible)
            assert left["voucher"] <= kept_eligible, f"{tenders=}\n{lines=}\n{past=}"
            assert vouchers_left * 500 + money_kept + left["gift"] >= kept, "goods kept are underpaid"
        assert money_kept == 0 and left["voucher"] == 0 and left["gift"] == 0


def test_an_invoice_is_reduced_before_any_cash_leaves() -> None:
    tenders = [Tender(Method("Cash"), 400), Tender(Method("Invoice"), 600)]
    lines = [SoldLine(500, 1000), SoldLine(500, 1000)]
    first = plan_refund(lines, tenders, [1000, 0]).choices[0]
    assert [(p.key, p.amount) for p in first.money_parts] == [("Invoice", 500)]
    lines[0] = SoldLine(500, 1000, returned=1000, returned_amount=500)
    then = plan_refund(lines, tenders, [0, 1000], [Refunded(first.money_parts)]).choices[0]
    assert [(p.key, p.amount) for p in then.money_parts] == [("Invoice", 100), ("Cash", 400)]


def test_two_cards_are_refunded_separately() -> None:
    tenders = [Tender(Method("Debit"), 500, payment=0), Tender(Method("Debit"), 500, payment=1)]
    choice = plan_refund([SoldLine(1000, 1000)], tenders, [1000]).choices[0]
    assert [(p.key, p.amount, p.payment) for p in choice.money_parts] == [("Debit", 500, 0), ("Debit", 500, 1)]


def test_a_card_is_refunded_before_anything_handed_back_as_cash() -> None:
    tenders = [Tender(Method("Cheque"), 500, payment=0), Tender(Method("Debit"), 500, payment=1)]
    choice = plan_refund([SoldLine(1000, 2000)], tenders, [1000]).choices[0]
    assert [(p.key, p.amount) for p in choice.money_parts] == [("Debit", 500)]


def test_partial_and_full_returns_of_discounted_voucher_line() -> None:
    # Two loaves normally $6.50 each, discounted to $10.00 net; paid with one $5 voucher + $5 cash.
    lines = [SoldLine(net=1000, quantity=2000, eligible=ELIGIBLE)]
    tenders = [Tender(VOUCHER, 500, 1), Tender(CASH, 500)]
    first = plan_refund(lines, tenders, [1000])
    assert first.amount == 500
    assert (first.choices[0].money, first.choices[0].vouchers) == (500, 0)
    # Returning the second loaf must now return the $5 voucher.
    after = [SoldLine(net=1000, quantity=2000, eligible=ELIGIBLE, returned=1000, returned_amount=500)]
    second = plan_refund(after, tenders, [1000], [Refunded(first.choices[0].money_parts)])
    assert second.amount == 500
    assert (second.choices[0].money, second.choices[0].vouchers) == (0, 1)


@pytest.mark.parametrize("seed", range(20))
def test_a_held_method_that_gave_change_gets_back_what_it_paid(seed: int) -> None:
    rng = random.Random(seed)
    card = Method("gift", same_form=True, change=True)
    for _ in range(300):
        lines = [SoldLine(rng.choice((1, 2, rng.randint(1, 700))), ONE * rng.randint(1, 3)) for _ in range(3)]
        total = sum(line.net for line in lines)
        step = rng.choice((5, 10))
        rounding = rng.randint(-(step // 2), step // 2)
        first = rng.choice((0, rng.randint(0, total - 1)))
        paid = total - first + rounding
        if paid <= 0:
            continue
        tenders = [Tender(Method("Debit"), first)] * bool(first) + [Tender(card, paid, payment=1)]
        past: list[Refunded] = []
        gift = cash = 0
        while any(line.returned < line.quantity for line in lines):
            left = [(line.quantity - line.returned) // ONE for line in lines]
            back = [ONE * rng.randint(0, pieces) for pieces in left]
            if not any(back):
                continue
            plan = plan_refund(lines, tenders, back, past, rounding)
            choice = plan.choices[0]
            held = sum(part.amount for part in choice.methods)
            assert choice.money - choice.rounding + held == plan.amount  # what the reports add up
            gift, cash = gift + held, cash + choice.money
            assert 0 <= gift <= paid and cash <= first
            past.append(Refunded(choice.money_parts, choice.methods))
            lines = [
                replace(line, returned=line.returned + q, returned_amount=line.returned_amount + amount)
                for line, q, amount in zip(lines, back, plan.line_amounts, strict=True)
            ]
        assert (gift, cash) == (paid, first)

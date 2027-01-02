"""Open the encrypted database and bring its schema up to date."""

from __future__ import annotations

import errno
import itertools
import logging
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sqlcipher3 import dbapi2 as sqlcipher  # type: ignore[import-untyped]

from .keys import sync_folder, validate_key
from .lock import CHECKING, OPEN, FolderLock, TillInUse, marked
from .permissions import (
    FileIdentity,
    FileIdentityMismatchError,
    FileMetadata,
    LocalReadbackSpaceError,
    PinnedDirectory,
    _HashingWriter,
    active_pinned_directory,
    pin_directory,
    try_to_restrict,
)

Connection = Any  # sqlcipher3 ships no type information

# A migration is never edited once a version has been released. Nothing has been
# released yet, so the first one is still being written.
MIGRATIONS = (
    # 1: catalogue, sales, refunds and stock
    """
    CREATE TABLE product (
        key TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        price INTEGER NOT NULL CHECK (price >= 0),
        category TEXT NOT NULL,
        weighed INTEGER NOT NULL DEFAULT 0,
        unit TEXT NOT NULL DEFAULT '',
        counted INTEGER NOT NULL DEFAULT 0,
        voucher_ok INTEGER NOT NULL DEFAULT 0,
        tax TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE tax_rate (
        key TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        points INTEGER NOT NULL CHECK (points >= 0)
    );
    CREATE TABLE setting (
        name TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    CREATE TABLE sale (
        id INTEGER PRIMARY KEY,
        checkout TEXT NOT NULL UNIQUE,
        at TEXT NOT NULL,
        clerk TEXT NOT NULL,
        total INTEGER NOT NULL,
        rounding INTEGER NOT NULL
    );
    CREATE TABLE sale_line (
        sale_id INTEGER NOT NULL REFERENCES sale(id),
        position INTEGER NOT NULL,
        product_key TEXT NOT NULL,
        name TEXT NOT NULL,
        price INTEGER NOT NULL,
        unit TEXT NOT NULL,
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        net INTEGER NOT NULL,
        typed_weight INTEGER NOT NULL,
        voucher_ok INTEGER NOT NULL,
        tax_points INTEGER NOT NULL,
        tax INTEGER NOT NULL,
        tax_included INTEGER NOT NULL,
        PRIMARY KEY (sale_id, position)
    );
    CREATE TABLE payment (
        sale_id INTEGER NOT NULL REFERENCES sale(id),
        position INTEGER NOT NULL,
        method TEXT NOT NULL,
        applied INTEGER NOT NULL,
        received INTEGER NOT NULL,
        vouchers INTEGER NOT NULL,
        denomination INTEGER NOT NULL,
        restricted INTEGER NOT NULL,
        same_form INTEGER NOT NULL,
        PRIMARY KEY (sale_id, position)
    );
    CREATE TABLE refund (
        id INTEGER PRIMARY KEY,
        request TEXT NOT NULL UNIQUE,
        sale_id INTEGER NOT NULL REFERENCES sale(id),
        at TEXT NOT NULL,
        clerk TEXT NOT NULL,
        reason TEXT NOT NULL,
        money INTEGER NOT NULL,
        money_paid INTEGER NOT NULL,
        handover TEXT NOT NULL
    );
    CREATE TABLE refund_line (
        refund_id INTEGER NOT NULL REFERENCES refund(id),
        position INTEGER NOT NULL,
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        amount INTEGER NOT NULL,
        tax INTEGER NOT NULL,
        PRIMARY KEY (refund_id, position)
    );
    CREATE TABLE refund_method (
        refund_id INTEGER NOT NULL REFERENCES refund(id),
        method TEXT NOT NULL,
        held INTEGER NOT NULL,
        amount INTEGER NOT NULL,
        vouchers INTEGER NOT NULL,
        forfeited INTEGER NOT NULL,
        given_by TEXT NOT NULL,
        payment INTEGER NOT NULL
    );
    CREATE TABLE stock_movement (
        id INTEGER PRIMARY KEY,
        product_key TEXT NOT NULL REFERENCES product(key),
        at TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('received', 'sold', 'returned', 'corrected', 'thrown out')),
        quantity INTEGER NOT NULL,
        sale_id INTEGER REFERENCES sale(id),
        note TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX stock_by_product ON stock_movement(product_key);
    """,
    # 2: people and their passcodes
    """
    CREATE TABLE person (
        name TEXT PRIMARY KEY,
        admin INTEGER NOT NULL DEFAULT 0,
        passcode TEXT NOT NULL DEFAULT '',
        failures INTEGER NOT NULL DEFAULT 0,
        locked_until REAL NOT NULL DEFAULT 0
    );
    """,
    # 3: discounts
    """
    ALTER TABLE sale ADD COLUMN discount INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE sale ADD COLUMN discount_label TEXT NOT NULL DEFAULT '';
    ALTER TABLE sale_line ADD COLUMN discount INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE discount_code (
        code TEXT PRIMARY KEY,
        points INTEGER NOT NULL DEFAULT 0,
        amount INTEGER NOT NULL DEFAULT 0
    );
    """,
    # 4: products taken off the sale screen
    "ALTER TABLE product ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0;",
    # 5: cover stock sums in the movement index
    """
    DROP INDEX IF EXISTS stock_by_product;
    CREATE INDEX stock_by_product ON stock_movement(product_key, quantity);
    """,
    # 6: payments taken and then reversed before their sale was finished; rows are only ever added
    """
    CREATE TABLE payment_reversal (
        id INTEGER PRIMARY KEY,
        request TEXT NOT NULL,
        position INTEGER NOT NULL,
        checkout TEXT NOT NULL,
        at TEXT NOT NULL,
        clerk TEXT NOT NULL,
        method TEXT NOT NULL,
        amount INTEGER NOT NULL,
        received INTEGER NOT NULL,
        authorised_by TEXT NOT NULL CHECK (authorised_by <> ''),
        UNIQUE (request, position)
    );
    CREATE INDEX reversal_by_checkout ON payment_reversal(checkout);
    CREATE TRIGGER payment_reversal_no_update BEFORE UPDATE ON payment_reversal
    BEGIN SELECT RAISE(ABORT, 'payment reversals are never changed'); END;
    CREATE TRIGGER payment_reversal_no_delete BEFORE DELETE ON payment_reversal
    BEGIN SELECT RAISE(ABORT, 'payment reversals are never deleted'); END;
    CREATE TRIGGER payment_reversal_no_replace BEFORE INSERT ON payment_reversal
    WHEN EXISTS (
        SELECT 1 FROM payment_reversal
        WHERE id = NEW.id OR (request = NEW.request AND position = NEW.position)
    )
    BEGIN SELECT RAISE(ABORT, 'payment reversals are never replaced'); END;
    """,
    # 7: per-line discounts and price overrides
    """
    ALTER TABLE sale_line ADD COLUMN discount_kind TEXT NOT NULL DEFAULT '';
    ALTER TABLE sale_line ADD COLUMN discount_value INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE sale_line ADD COLUMN discount_cents INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE sale_line ADD COLUMN discount_label TEXT NOT NULL DEFAULT '';
    """,
    # 8: product preset tare and immutable gross/tare/net weights on sale lines
    """
    ALTER TABLE product ADD COLUMN tare INTEGER NOT NULL DEFAULT 0 CHECK (tare >= 0);
    ALTER TABLE sale_line ADD COLUMN gross_weight INTEGER NOT NULL DEFAULT 0 CHECK (gross_weight >= 0);
    ALTER TABLE sale_line ADD COLUMN tare_weight INTEGER NOT NULL DEFAULT 0 CHECK (tare_weight >= 0);
    ALTER TABLE sale_line ADD COLUMN tare_source TEXT NOT NULL DEFAULT '';
    UPDATE sale_line SET gross_weight = quantity WHERE unit <> '' AND product_key <> '';
    """,
    # 9: opens of the cash drawer without a sale, cash taken out and float put in; rows are only ever added
    """
    CREATE TABLE cash_drawer_event (
        id INTEGER PRIMARY KEY,
        request TEXT NOT NULL UNIQUE,
        at TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('no_sale', 'cash_drop', 'float_top_up')),
        amount INTEGER NOT NULL CHECK (typeof(amount) = 'integer'),
        clerk TEXT NOT NULL CHECK (clerk <> ''),
        reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
        authorised_by TEXT NOT NULL,
        CHECK (
            (kind = 'no_sale' AND amount = 0)
            OR (kind = 'cash_drop' AND amount < 0)
            OR (kind = 'float_top_up' AND amount > 0)
        )
    );
    CREATE TRIGGER cash_drawer_event_no_update BEFORE UPDATE ON cash_drawer_event
    BEGIN SELECT RAISE(ABORT, 'drawer events are never changed'); END;
    CREATE TRIGGER cash_drawer_event_no_delete BEFORE DELETE ON cash_drawer_event
    BEGIN SELECT RAISE(ABORT, 'drawer events are never deleted'); END;
    CREATE TRIGGER cash_drawer_event_no_replace BEFORE INSERT ON cash_drawer_event
    WHEN EXISTS (SELECT 1 FROM cash_drawer_event WHERE id = NEW.id OR request = NEW.request)
    BEGIN SELECT RAISE(ABORT, 'drawer events are never replaced'); END;
    CREATE INDEX drawer_event_by_time ON cash_drawer_event(at);
    CREATE INDEX sale_by_time ON sale(at);
    CREATE INDEX refund_by_time ON refund(at);
    """,
    # 10: baskets set aside unpaid. A resumed one keeps its row until its sale is saved or cleared.
    """
    CREATE TABLE parked_cart (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        checkout TEXT NOT NULL UNIQUE,
        at TEXT NOT NULL,
        clerk TEXT NOT NULL,
        note TEXT NOT NULL DEFAULT '',
        resumed INTEGER NOT NULL DEFAULT 0,
        discount_label TEXT NOT NULL DEFAULT '',
        discount_points INTEGER NOT NULL DEFAULT 0,
        discount_amount INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE parked_line (
        parked_id INTEGER NOT NULL REFERENCES parked_cart(id) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        product_key TEXT NOT NULL,
        name TEXT NOT NULL,
        price INTEGER NOT NULL CHECK (price >= 0),
        category TEXT NOT NULL,
        weighed INTEGER NOT NULL,
        unit TEXT NOT NULL,
        voucher_ok INTEGER NOT NULL,
        tax TEXT NOT NULL,
        custom INTEGER NOT NULL,
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        typed_weight INTEGER NOT NULL,
        tax_points INTEGER NOT NULL,
        tax_included INTEGER NOT NULL,
        discount_kind TEXT NOT NULL,
        discount_value INTEGER NOT NULL,
        discount_label TEXT NOT NULL,
        tare_weight INTEGER NOT NULL,
        tare_source TEXT NOT NULL,
        PRIMARY KEY (parked_id, position)
    );
    """,
    # 11: optional barcode and short lookup code
    """
    ALTER TABLE product ADD COLUMN barcode TEXT NOT NULL DEFAULT '';
    ALTER TABLE product ADD COLUMN code TEXT NOT NULL DEFAULT '';
    CREATE UNIQUE INDEX product_by_barcode ON product(barcode) WHERE barcode <> '';
    CREATE UNIQUE INDEX product_by_code ON product(code) WHERE code <> '';
    ALTER TABLE parked_line ADD COLUMN barcode TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_line ADD COLUMN code TEXT NOT NULL DEFAULT '';
    """,
    # 12: a checkout that has taken money, or may have, until its sale is saved or the money is given
    # back. Its lines have the columns of parked_line.
    """
    CREATE TABLE pending_checkout (
        checkout TEXT PRIMARY KEY,
        at TEXT NOT NULL,
        clerk TEXT NOT NULL,
        parked_id INTEGER REFERENCES parked_cart(id) ON DELETE SET NULL,
        total INTEGER NOT NULL CHECK (total >= 0),
        rounding INTEGER NOT NULL,
        cash_step INTEGER NOT NULL CHECK (cash_step > 0),
        discount_label TEXT NOT NULL,
        discount_points INTEGER NOT NULL,
        discount_amount INTEGER NOT NULL
    );
    CREATE TABLE pending_line (
        checkout TEXT NOT NULL REFERENCES pending_checkout(checkout) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        product_key TEXT NOT NULL,
        name TEXT NOT NULL,
        price INTEGER NOT NULL CHECK (price >= 0),
        category TEXT NOT NULL,
        weighed INTEGER NOT NULL,
        unit TEXT NOT NULL,
        voucher_ok INTEGER NOT NULL,
        tax TEXT NOT NULL,
        custom INTEGER NOT NULL,
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        typed_weight INTEGER NOT NULL,
        tax_points INTEGER NOT NULL,
        tax_included INTEGER NOT NULL,
        discount_kind TEXT NOT NULL,
        discount_value INTEGER NOT NULL,
        discount_label TEXT NOT NULL,
        tare_weight INTEGER NOT NULL,
        tare_source TEXT NOT NULL,
        barcode TEXT NOT NULL,
        code TEXT NOT NULL,
        PRIMARY KEY (checkout, position)
    );
    CREATE TABLE pending_payment (
        checkout TEXT NOT NULL REFERENCES pending_checkout(checkout) ON DELETE CASCADE,
        position INTEGER NOT NULL,
        method TEXT NOT NULL,
        applied INTEGER NOT NULL CHECK (applied >= 0),
        received INTEGER NOT NULL CHECK (received >= 0),
        denomination INTEGER NOT NULL,
        restricted INTEGER NOT NULL,
        same_form INTEGER NOT NULL,
        settled INTEGER NOT NULL CHECK (settled IN (0, 1)),
        PRIMARY KEY (checkout, position)
    );
    """,
    # 13: index refund lookups by sale and refund methods by refund
    """
    CREATE INDEX refund_by_sale ON refund(sale_id);
    CREATE INDEX refund_method_by_refund ON refund_method(refund_id);
    """,
    # 14: closed days. Each keeps the last sale, refund and drawer event it took in, so the next day
    # starts right after them whatever the clock says; rows are only ever added. A till set up before
    # has shown its recovery key already.
    """
    CREATE TABLE day_close (
        id INTEGER PRIMARY KEY,
        at TEXT NOT NULL,
        closed_by TEXT NOT NULL CHECK (closed_by <> ''),
        opening_float INTEGER NOT NULL,
        cash_sales INTEGER NOT NULL,
        cash_refunds INTEGER NOT NULL,
        top_ups INTEGER NOT NULL,
        drops INTEGER NOT NULL,
        expected INTEGER NOT NULL,
        counted INTEGER NOT NULL CHECK (counted >= 0),
        last_sale INTEGER NOT NULL,
        last_refund INTEGER NOT NULL,
        last_event INTEGER NOT NULL
    );
    CREATE TRIGGER day_close_no_update BEFORE UPDATE ON day_close
    BEGIN SELECT RAISE(ABORT, 'closed days are never changed'); END;
    CREATE TRIGGER day_close_no_delete BEFORE DELETE ON day_close
    BEGIN SELECT RAISE(ABORT, 'closed days are never deleted'); END;
    CREATE TRIGGER day_close_no_replace BEFORE INSERT ON day_close
    WHEN EXISTS (SELECT 1 FROM day_close WHERE id = NEW.id)
    BEGIN SELECT RAISE(ABORT, 'closed days are never replaced'); END;
    INSERT INTO setting SELECT 'setup.recovery_confirmed', '1' FROM setting WHERE name = 'setup.done';
    """,
    # 15: payouts. Kinds, payees and rates are the owner's to change. A payout copies the names and the
    # rate it was made with, and is only ever added: a wrong one is reversed by a second row with the
    # opposite amounts. Stock a payout paid for is linked to it.
    """
    CREATE TABLE payee_kind (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL CHECK (name <> ''),
        brings_stock INTEGER NOT NULL DEFAULT 0,
        active INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE payee (
        id INTEGER PRIMARY KEY,
        kind_id INTEGER NOT NULL REFERENCES payee_kind(id),
        name TEXT NOT NULL CHECK (name <> ''),
        active INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE payout_rate (
        id INTEGER PRIMARY KEY,
        kind_id INTEGER REFERENCES payee_kind(id),
        unit TEXT NOT NULL CHECK (unit <> ''),
        cents INTEGER NOT NULL CHECK (typeof(cents) = 'integer' AND cents > 0),
        active INTEGER NOT NULL DEFAULT 1
    );
    CREATE TABLE payout (
        id INTEGER PRIMARY KEY,
        request TEXT NOT NULL UNIQUE,
        at TEXT NOT NULL,
        payee_id INTEGER NOT NULL REFERENCES payee(id),
        payee TEXT NOT NULL CHECK (payee <> ''),
        kind TEXT NOT NULL CHECK (kind <> ''),
        rate INTEGER CHECK (rate IS NULL OR (typeof(rate) = 'integer' AND rate > 0)),
        unit TEXT NOT NULL,
        quantity INTEGER CHECK (quantity IS NULL OR (typeof(quantity) = 'integer' AND quantity > 0)),
        amount INTEGER NOT NULL CHECK (typeof(amount) = 'integer'),
        paid INTEGER NOT NULL CHECK (typeof(paid) = 'integer'),
        source TEXT NOT NULL CHECK (source IN ('cash', 'other')),
        note TEXT NOT NULL,
        clerk TEXT NOT NULL CHECK (clerk <> ''),
        authorised_by TEXT NOT NULL CHECK (authorised_by <> ''),
        reverses INTEGER UNIQUE REFERENCES payout(id),
        CHECK ((rate IS NULL) = (quantity IS NULL) AND (rate IS NULL) = (unit = '')),
        CHECK (rate IS NULL OR abs(amount) = (rate * quantity + 500) / 1000),
        CHECK (source = 'cash' OR paid = amount),
        CHECK ((reverses IS NULL AND amount > 0 AND paid > 0) OR (reverses IS NOT NULL AND amount < 0 AND paid < 0))
    );
    CREATE TRIGGER payout_no_update BEFORE UPDATE ON payout
    BEGIN SELECT RAISE(ABORT, 'payouts are never changed'); END;
    CREATE TRIGGER payout_no_delete BEFORE DELETE ON payout
    BEGIN SELECT RAISE(ABORT, 'payouts are never deleted'); END;
    CREATE TRIGGER payout_no_replace BEFORE INSERT ON payout
    WHEN EXISTS (
        SELECT 1 FROM payout WHERE id = NEW.id OR request = NEW.request OR reverses = NEW.reverses
    )
    BEGIN SELECT RAISE(ABORT, 'payouts are never replaced, and reversed only once'); END;
    CREATE TRIGGER payout_reversal_is_exact BEFORE INSERT ON payout
    WHEN NEW.reverses IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM payout WHERE id = NEW.reverses AND reverses IS NULL AND payee_id = NEW.payee_id
        AND amount = -NEW.amount AND paid = -NEW.paid AND source = NEW.source
    )
    BEGIN SELECT RAISE(ABORT, 'a reversal must undo one whole payout'); END;
    CREATE TABLE payout_receipt (
        payout_id INTEGER NOT NULL REFERENCES payout(id),
        movement_id INTEGER NOT NULL REFERENCES stock_movement(id),
        PRIMARY KEY (payout_id, movement_id)
    );
    CREATE INDEX payout_by_movement ON payout_receipt(movement_id);
    CREATE TRIGGER payout_receipt_no_update BEFORE UPDATE ON payout_receipt
    BEGIN SELECT RAISE(ABORT, 'payouts are never changed'); END;
    CREATE TRIGGER payout_receipt_no_delete BEFORE DELETE ON payout_receipt
    BEGIN SELECT RAISE(ABORT, 'payouts are never deleted'); END;
    CREATE TRIGGER payout_receipt_paid_once BEFORE INSERT ON payout_receipt
    WHEN NOT EXISTS (SELECT 1 FROM stock_movement WHERE id = NEW.movement_id AND kind = 'received')
    OR EXISTS (
        SELECT 1 FROM payout_receipt r WHERE r.movement_id = NEW.movement_id
        AND NOT EXISTS (SELECT 1 FROM payout p WHERE p.reverses = r.payout_id)
    )
    BEGIN SELECT RAISE(ABORT, 'only stock received and not paid for yet can go with a payout'); END;
    ALTER TABLE day_close ADD COLUMN payouts INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE day_close ADD COLUMN last_payout INTEGER NOT NULL DEFAULT 0;
    """,
    # 16: reports. A sale line keeps the category it was sold in; one sold before this gets the category its
    # product has now, the nearest there is. Report layouts are the owner's to change.
    """
    ALTER TABLE sale_line ADD COLUMN category TEXT NOT NULL DEFAULT '';
    UPDATE sale_line SET category =
        coalesce((SELECT category FROM product WHERE product.key = sale_line.product_key), '');
    CREATE TABLE report_layout (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL CHECK (name <> ''),
        report TEXT NOT NULL,
        grouping TEXT NOT NULL,
        columns TEXT NOT NULL,
        period TEXT NOT NULL,
        first_day TEXT NOT NULL,
        last_day TEXT NOT NULL
    );
    """,
    # 17: ways of paying that the owner sets up, and invoices. Before this every till had the demo's made-up
    # voucher; one that has taken it keeps it. So does one whose owner has marked other products for it than
    # the four samples that came marked, but there it is switched off. Each product now has a list of the methods for marked products
    # that may pay for it, and so has each line sold. What an invoice was for and how it was paid are only
    # ever added to: a wrong payment is undone by a second row with the opposite amounts.
    """
    CREATE TABLE payment_method (
        key TEXT PRIMARY KEY,
        name TEXT NOT NULL CHECK (name <> ''),
        denomination INTEGER NOT NULL CHECK (typeof(denomination) = 'integer' AND denomination >= 0),
        restricted INTEGER NOT NULL,
        same_form INTEGER NOT NULL,
        gives_change INTEGER NOT NULL,
        active INTEGER NOT NULL,
        CHECK (NOT restricted OR (same_form AND NOT gives_change)),
        CHECK (NOT (denomination > 0 AND same_form AND gives_change))
    );
    CREATE UNIQUE INDEX payment_method_by_name ON payment_method(name COLLATE NOCASE);
    INSERT INTO payment_method SELECT 'Voucher', 'Town voucher', 500, 1, 1, 0, 1
        WHERE EXISTS (SELECT 1 FROM payment WHERE method = 'Voucher')
        OR EXISTS (SELECT 1 FROM pending_payment WHERE method = 'Voucher')
        OR EXISTS (SELECT 1 FROM payment_reversal WHERE method = 'Voucher');
    INSERT INTO payment_method SELECT 'Voucher', 'Town voucher', 500, 1, 1, 0, 0
        WHERE NOT EXISTS (SELECT 1 FROM payment_method) AND EXISTS (SELECT 1 FROM product WHERE voucher_ok)
        AND EXISTS (SELECT 1 FROM product WHERE voucher_ok <> (key IN ('bread', 'juice', 'cheese', 'jam')));
    ALTER TABLE product ADD COLUMN eligible TEXT NOT NULL DEFAULT '';
    ALTER TABLE sale_line ADD COLUMN eligible TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_line ADD COLUMN eligible TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_line ADD COLUMN eligible TEXT NOT NULL DEFAULT '';
    UPDATE product SET eligible = 'Voucher' WHERE voucher_ok AND EXISTS (SELECT 1 FROM payment_method);
    UPDATE sale_line SET eligible = 'Voucher' WHERE voucher_ok AND EXISTS (SELECT 1 FROM payment_method);
    UPDATE parked_line SET eligible = 'Voucher' WHERE voucher_ok AND EXISTS (SELECT 1 FROM payment_method);
    UPDATE pending_line SET eligible = 'Voucher' WHERE voucher_ok AND EXISTS (SELECT 1 FROM payment_method);
    ALTER TABLE product DROP COLUMN voucher_ok;
    ALTER TABLE sale_line DROP COLUMN voucher_ok;
    ALTER TABLE parked_line DROP COLUMN voucher_ok;
    ALTER TABLE pending_line DROP COLUMN voucher_ok;
    ALTER TABLE payment ADD COLUMN gives_change INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE pending_payment ADD COLUMN gives_change INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE pending_payment ADD COLUMN customer TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_payment ADD COLUMN note TEXT NOT NULL DEFAULT '';
    CREATE TABLE invoice (
        sale_id INTEGER PRIMARY KEY REFERENCES sale(id),
        customer TEXT NOT NULL CHECK (customer <> ''),
        note TEXT NOT NULL,
        amount INTEGER NOT NULL CHECK (typeof(amount) = 'integer' AND amount > 0)
    );
    INSERT INTO invoice SELECT sale_id, 'No name', '', sum(applied) FROM payment
        WHERE method = 'Invoice' GROUP BY sale_id HAVING sum(applied) > 0;
    CREATE TRIGGER invoice_no_update BEFORE UPDATE ON invoice
    BEGIN SELECT RAISE(ABORT, 'invoices are never changed'); END;
    CREATE TRIGGER invoice_no_delete BEFORE DELETE ON invoice
    BEGIN SELECT RAISE(ABORT, 'invoices are never deleted'); END;
    CREATE TRIGGER invoice_no_replace BEFORE INSERT ON invoice
    WHEN EXISTS (SELECT 1 FROM invoice WHERE sale_id = NEW.sale_id)
    BEGIN SELECT RAISE(ABORT, 'invoices are never replaced'); END;
    CREATE TABLE invoice_payment (
        id INTEGER PRIMARY KEY,
        request TEXT NOT NULL UNIQUE,
        at TEXT NOT NULL,
        invoice_id INTEGER NOT NULL REFERENCES invoice(sale_id),
        way TEXT NOT NULL CHECK (way <> ''),
        amount INTEGER NOT NULL CHECK (typeof(amount) = 'integer'),
        paid INTEGER NOT NULL CHECK (typeof(paid) = 'integer'),
        note TEXT NOT NULL,
        clerk TEXT NOT NULL CHECK (clerk <> ''),
        authorised_by TEXT NOT NULL CHECK (authorised_by <> ''),
        reverses INTEGER UNIQUE REFERENCES invoice_payment(id),
        CHECK (way = 'Cash' OR paid = amount),
        CHECK ((reverses IS NULL AND amount > 0 AND paid >= 0) OR (reverses IS NOT NULL AND amount < 0 AND paid <= 0))
    );
    CREATE INDEX invoice_payment_by_invoice ON invoice_payment(invoice_id);
    CREATE TRIGGER invoice_payment_no_update BEFORE UPDATE ON invoice_payment
    BEGIN SELECT RAISE(ABORT, 'payments of invoices are never changed'); END;
    CREATE TRIGGER invoice_payment_no_delete BEFORE DELETE ON invoice_payment
    BEGIN SELECT RAISE(ABORT, 'payments of invoices are never deleted'); END;
    CREATE TRIGGER invoice_payment_no_replace BEFORE INSERT ON invoice_payment
    WHEN EXISTS (
        SELECT 1 FROM invoice_payment WHERE id = NEW.id OR request = NEW.request OR reverses = NEW.reverses
    )
    BEGIN SELECT RAISE(ABORT, 'payments of invoices are never replaced, and undone only once'); END;
    CREATE TRIGGER invoice_paid_once BEFORE INSERT ON invoice_payment
    WHEN NEW.reverses IS NULL AND EXISTS (
        SELECT 1 FROM invoice_payment p WHERE p.invoice_id = NEW.invoice_id AND p.reverses IS NULL
        AND NOT EXISTS (SELECT 1 FROM invoice_payment r WHERE r.reverses = p.id)
    )
    BEGIN SELECT RAISE(ABORT, 'that invoice is already paid'); END;
    CREATE TRIGGER invoice_undone_exactly BEFORE INSERT ON invoice_payment
    WHEN NEW.reverses IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM invoice_payment WHERE id = NEW.reverses AND reverses IS NULL AND invoice_id = NEW.invoice_id
        AND amount = -NEW.amount AND paid = -NEW.paid AND way = NEW.way
    )
    BEGIN SELECT RAISE(ABORT, 'that must undo one whole payment'); END;
    ALTER TABLE day_close ADD COLUMN invoice_cash INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE day_close ADD COLUMN last_invoice_payment INTEGER NOT NULL DEFAULT 0;
    """,
    # 18: an unfinished checkout with an invoice from before invoices had a customer gets the same one as the
    # sales saved then, or it could never be saved.
    """
    UPDATE pending_payment SET customer = 'No name' WHERE method = 'Invoice' AND customer = '';
    """,
    # 19: optional small catalogue pictures, included automatically in database backups
    "ALTER TABLE product ADD COLUMN picture BLOB NOT NULL DEFAULT X'';",
    # 20: manual price edits and authenticated decisions on agent proposals.
    """
    CREATE TABLE catalog_audit (
        id INTEGER PRIMARY KEY,
        at TEXT NOT NULL,
        actor TEXT NOT NULL,
        product_key TEXT NOT NULL,
        kind TEXT NOT NULL,
        decision TEXT NOT NULL,
        proposal_id TEXT UNIQUE,
        epoch TEXT,
        before TEXT,
        after TEXT
    );
    CREATE INDEX catalog_audit_epoch ON catalog_audit(epoch, id);
    """,
    # 21: speed up standing invoice payment lookups by invoice_id and reverses.
    """
    CREATE INDEX invoice_payment_by_invoice_reverses ON invoice_payment(invoice_id, reverses);
    """,
    # 22: epoch-second expression indexes for offset-agnostic report and payout periods, and a stock receipt index
    # for finding unpaid deliveries in newest-first order without scanning all movements.
    """
    CREATE INDEX sale_by_epoch ON sale(CAST(strftime('%s', at) AS INTEGER));
    CREATE INDEX refund_by_epoch ON refund(CAST(strftime('%s', at) AS INTEGER));
    CREATE INDEX payout_by_epoch ON payout(CAST(strftime('%s', at) AS INTEGER));
    CREATE INDEX invoice_payment_by_epoch ON invoice_payment(CAST(strftime('%s', at) AS INTEGER));
    CREATE INDEX payment_reversal_by_epoch ON payment_reversal(CAST(strftime('%s', at) AS INTEGER));
    CREATE INDEX stock_by_kind_id ON stock_movement(kind, id);
    """,
    # 23: pinned favourites and their tile order on the Favourites tab.
    """
    ALTER TABLE product ADD COLUMN favourite INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE product ADD COLUMN favourite_order INTEGER NOT NULL DEFAULT 0;
    """,
    # 24: soft deactivation of cashiers; existing people stay active
    """
    ALTER TABLE person ADD COLUMN active INTEGER NOT NULL DEFAULT 1;
    """,
    # 25: optional parent group name and size label on each product row so multi-size items share one sell tile.
    """
    ALTER TABLE product ADD COLUMN group_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE product ADD COLUMN size_label TEXT NOT NULL DEFAULT '';
    """,
    # 26: the index that 21 made redundant. Some databases may have lost it already.
    "DROP INDEX IF EXISTS invoice_payment_by_invoice;",
    # 27: a till set up before cash rounding was a setting rounded to 5 cents, and goes on doing so. Each sale
    # keeps the step it was rounded to, for its refunds; one saved before this gets the till's.
    """
    INSERT OR IGNORE INTO setting SELECT 'cash.step', '5'
        WHERE (EXISTS (SELECT 1 FROM setting WHERE name = 'setup.recovery_confirmed')
            OR EXISTS (SELECT 1 FROM sale))
        AND NOT EXISTS (SELECT 1 FROM payment WHERE
            (method = 'Cash' AND (applied % 5 <> 0 OR received % 5 <> 0))
            OR (gives_change AND (received - applied) % 5 <> 0));
    ALTER TABLE sale ADD COLUMN cash_step INTEGER NOT NULL DEFAULT 1 CHECK (cash_step > 0);
    UPDATE sale SET cash_step = (SELECT CASE
        WHEN EXISTS (SELECT 1 FROM payment p WHERE p.sale_id = sale.id AND (
            (p.method = 'Cash' AND (p.applied % 5 <> 0 OR p.received % 5 <> 0))
            OR (p.gives_change AND (p.received - p.applied) % 5 <> 0))) THEN 1
        WHEN abs(sale.rounding) > 2 THEN 10
        WHEN sale.rounding <> 0 AND till.step = 1 THEN 5
        WHEN till.step = 10 AND EXISTS (SELECT 1 FROM payment p WHERE p.sale_id = sale.id AND (
            (p.method = 'Cash' AND (p.applied % 10 <> 0 OR p.received % 10 <> 0))
            OR (p.gives_change AND (p.received - p.applied) % 10 <> 0))) THEN 5
        ELSE till.step END
        FROM (SELECT coalesce((SELECT CAST(value AS INTEGER) FROM setting WHERE name = 'cash.step'), 1)
            AS step) AS till);
    """,
    # 28: a held or unfinished basket keeps each product's group and size apart from its name
    """
    ALTER TABLE parked_line ADD COLUMN group_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_line ADD COLUMN size_label TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_line ADD COLUMN group_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_line ADD COLUMN size_label TEXT NOT NULL DEFAULT '';
    """,
    # 29: where each product was sourced. A sale line keeps what it was when sold. Lines sold before this
    # have none: it was not recorded.
    """
    ALTER TABLE product ADD COLUMN supplier TEXT NOT NULL DEFAULT '';
    ALTER TABLE sale_line ADD COLUMN supplier TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_line ADD COLUMN supplier TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_line ADD COLUMN supplier TEXT NOT NULL DEFAULT '';
    """,
    # 30: 8 took every line with a unit for a weighed one, so a product sold by the piece with a unit, such as a
    # bunch, could not be restocked. Only a line that cannot have been weighed is put right: the product is still
    # sold by the piece in that unit, which is not one a scale weighs in, and nothing about the line says weight.
    """
    UPDATE sale_line SET gross_weight = 0
        WHERE gross_weight = quantity AND tare_weight = 0 AND tare_source = '' AND NOT typed_weight
        AND quantity % 1000 = 0 AND lower(unit) NOT IN ('kg', 'lb', 'g', 'oz')
        AND EXISTS (SELECT 1 FROM product WHERE product.key = sale_line.product_key
            AND NOT product.weighed AND product.unit = sale_line.unit);
    """,
    # 31: corrections of the way a saved sale was paid. The payment stays as it was rung up, and from here on
    # cannot be changed; each correction is a row beside it, and only ever added. standing_payment is each
    # payment as it stands now.
    """
    CREATE TRIGGER payment_no_update BEFORE UPDATE ON payment
    BEGIN SELECT RAISE(ABORT, 'payments are never changed'); END;
    CREATE TRIGGER payment_no_delete BEFORE DELETE ON payment
    BEGIN SELECT RAISE(ABORT, 'payments are never deleted'); END;
    CREATE TRIGGER payment_no_replace BEFORE INSERT ON payment
    WHEN EXISTS (SELECT 1 FROM payment WHERE sale_id = NEW.sale_id AND position = NEW.position)
    BEGIN SELECT RAISE(ABORT, 'payments are never replaced'); END;
    CREATE TABLE payment_correction (
        id INTEGER PRIMARY KEY,
        request TEXT NOT NULL UNIQUE,
        at TEXT NOT NULL,
        sale_id INTEGER NOT NULL,
        position INTEGER NOT NULL,
        previous INTEGER UNIQUE REFERENCES payment_correction(id),
        old_method TEXT NOT NULL CHECK (old_method <> ''),
        old_amount INTEGER NOT NULL CHECK (typeof(old_amount) = 'integer' AND old_amount >= 0),
        new_method TEXT NOT NULL CHECK (new_method <> ''),
        new_amount INTEGER NOT NULL CHECK (typeof(new_amount) = 'integer' AND new_amount >= 0),
        reason TEXT NOT NULL CHECK (length(trim(reason)) > 0),
        clerk TEXT NOT NULL CHECK (clerk <> ''),
        authorised_by TEXT NOT NULL CHECK (authorised_by <> ''),
        FOREIGN KEY (sale_id, position) REFERENCES payment(sale_id, position),
        CHECK (old_method <> new_method)
    );
    CREATE INDEX correction_by_payment ON payment_correction(sale_id, position);
    CREATE UNIQUE INDEX correction_first ON payment_correction(sale_id, position) WHERE previous IS NULL;
    CREATE INDEX correction_by_epoch ON payment_correction(CAST(strftime('%s', at) AS INTEGER));
    CREATE TRIGGER payment_correction_no_update BEFORE UPDATE ON payment_correction
    BEGIN SELECT RAISE(ABORT, 'corrections are never changed'); END;
    CREATE TRIGGER payment_correction_no_delete BEFORE DELETE ON payment_correction
    BEGIN SELECT RAISE(ABORT, 'corrections are never deleted'); END;
    CREATE TRIGGER payment_correction_no_replace BEFORE INSERT ON payment_correction
    WHEN EXISTS (
        SELECT 1 FROM payment_correction WHERE id = NEW.id OR request = NEW.request OR previous = NEW.previous
        OR (NEW.previous IS NULL AND previous IS NULL AND sale_id = NEW.sale_id AND position = NEW.position)
    )
    BEGIN SELECT RAISE(ABORT, 'corrections are never replaced'); END;
    CREATE VIEW standing_payment AS
        SELECT p.sale_id, p.position, coalesce(c.new_method, p.method) AS method,
            coalesce(c.new_amount, p.applied) AS applied, coalesce(c.new_amount, p.received) AS received,
            CASE WHEN c.id IS NULL THEN p.vouchers ELSE 0 END AS vouchers,
            CASE WHEN c.id IS NULL THEN p.denomination ELSE 0 END AS denomination,
            CASE WHEN c.id IS NULL THEN p.restricted ELSE 0 END AS restricted,
            CASE WHEN c.id IS NULL THEN p.same_form ELSE 0 END AS same_form,
            CASE WHEN c.id IS NULL THEN p.gives_change ELSE 0 END AS gives_change,
            coalesce(c.id, 0) AS correction
        FROM payment p LEFT JOIN payment_correction c ON c.sale_id = p.sale_id AND c.position = p.position
            AND NOT EXISTS (SELECT 1 FROM payment_correction n WHERE n.previous = c.id);
    CREATE TRIGGER payment_correction_follows_on BEFORE INSERT ON payment_correction
    WHEN NOT EXISTS (
        SELECT 1 FROM standing_payment WHERE sale_id = NEW.sale_id AND position = NEW.position
        AND method = NEW.old_method AND applied = NEW.old_amount AND correction = coalesce(NEW.previous, 0)
    )
    BEGIN SELECT RAISE(ABORT, 'a correction must follow on from how the payment stands'); END;
    ALTER TABLE day_close ADD COLUMN cash_corrections INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE day_close ADD COLUMN last_payment_correction INTEGER NOT NULL DEFAULT 0;
    """,
    # 32: groups are now picked from those in use, so each needs one spelling: that of its oldest product.
    # NOCASE folds only ASCII; the screens also compare without case, so another spelling does no harm.
    """
    UPDATE product SET group_name = trim(group_name) WHERE group_name <> trim(group_name);
    UPDATE product SET group_name = (
        SELECT first.group_name FROM product AS first
        WHERE first.group_name = product.group_name COLLATE NOCASE ORDER BY first.rowid LIMIT 1
    ) WHERE group_name <> '';
    """,
    # 33: optional cash denomination breakdown recorded when closing the day
    """
    ALTER TABLE day_close ADD COLUMN denominations TEXT;
    """,
    # 34: per-product low-stock alert threshold in thousandths (NULL disables alerts) and history index
    """
    ALTER TABLE product ADD COLUMN low_stock_threshold INTEGER CHECK (low_stock_threshold IS NULL OR low_stock_threshold >= 0);
    CREATE INDEX stock_by_product_id ON stock_movement(product_key, id);
    """,
    # 35: optional unit cost in whole cents (NULL when unset). Sale, parked, and pending lines keep a
    # snapshot of the unit cost as it was when sold; lines saved before this stay NULL (unknown).
    """
    ALTER TABLE product ADD COLUMN cost INTEGER DEFAULT NULL CHECK (cost IS NULL OR cost >= 0);
    ALTER TABLE sale_line ADD COLUMN cost INTEGER DEFAULT NULL CHECK (cost IS NULL OR cost >= 0);
    ALTER TABLE parked_line ADD COLUMN cost INTEGER DEFAULT NULL CHECK (cost IS NULL OR cost >= 0);
    ALTER TABLE pending_line ADD COLUMN cost INTEGER DEFAULT NULL CHECK (cost IS NULL OR cost >= 0);
    """,
    # 36: whether each returned line went back into stock, and the cost that came back with it, in cents. Only
    # goods put back take their cost back. A refund saved before this has neither: what was chosen is not on
    # the row, and nothing is reversed for it.
    """
    ALTER TABLE refund_line ADD COLUMN restocked INTEGER CHECK (restocked IN (0, 1));
    ALTER TABLE refund_line ADD COLUMN cost_back INTEGER CHECK (cost_back IS NULL OR cost_back >= 0);
    """,
    # 37: invoice due dates and append-only part payments up to the net invoice amount.
    """
    ALTER TABLE invoice ADD COLUMN due_at TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_payment ADD COLUMN due_at TEXT NOT NULL DEFAULT '';
    DROP TRIGGER IF EXISTS invoice_paid_once;
    CREATE TRIGGER invoice_no_overpayment BEFORE INSERT ON invoice_payment
    WHEN NEW.reverses IS NULL AND (
        SELECT coalesce(sum(p.amount), 0)
        FROM invoice_payment p
        WHERE p.invoice_id = NEW.invoice_id
          AND p.reverses IS NULL
          AND NOT EXISTS (SELECT 1 FROM invoice_payment r WHERE r.reverses = p.id)
    ) + NEW.amount > (
        SELECT v.amount - coalesce(
            (SELECT sum(m.amount) FROM refund r JOIN refund_method m ON m.refund_id = r.id
             WHERE r.sale_id = v.sale_id AND m.given_by = 'Invoice'), 0)
        FROM invoice v WHERE v.sale_id = NEW.invoice_id
    )
    BEGIN SELECT RAISE(ABORT, 'payment exceeds what is owed on that invoice'); END;
    """,
    # 38: free-text notes on a sale and on individual lines, kept across hold, restart recovery, and saved sales.
    """
    ALTER TABLE sale ADD COLUMN note TEXT NOT NULL DEFAULT '';
    ALTER TABLE sale_line ADD COLUMN note TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_cart ADD COLUMN sale_note TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_line ADD COLUMN note TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_checkout ADD COLUMN note TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_line ADD COLUMN note TEXT NOT NULL DEFAULT '';
    """,
    # 39: canonical customer directory, nullable customer links on sales/parked/pending/invoices, and backfill
    # from historical invoice customer names while leaving existing invoice rows untouched and immutable.
    """
    CREATE TABLE customer (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL CHECK (length(trim(name)) > 0),
        phone TEXT NOT NULL DEFAULT '',
        email TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        active INTEGER NOT NULL DEFAULT 1,
        created_at TEXT NOT NULL DEFAULT ''
    );
    CREATE UNIQUE INDEX customer_by_name ON customer(name COLLATE NOCASE);
    ALTER TABLE sale ADD COLUMN customer_id INTEGER REFERENCES customer(id);
    ALTER TABLE sale ADD COLUMN customer_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_cart ADD COLUMN customer_id INTEGER REFERENCES customer(id);
    ALTER TABLE parked_cart ADD COLUMN customer_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_checkout ADD COLUMN customer_id INTEGER REFERENCES customer(id);
    ALTER TABLE pending_checkout ADD COLUMN customer_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_payment ADD COLUMN customer_id INTEGER REFERENCES customer(id);
    ALTER TABLE invoice ADD COLUMN customer_id INTEGER REFERENCES customer(id);
    CREATE INDEX sale_by_customer ON sale(customer_id);
    CREATE INDEX invoice_by_customer ON invoice(customer_id);
    INSERT OR IGNORE INTO customer (name, created_at)
    SELECT name, created_at FROM (
        SELECT trim(v.customer) AS name, max(v.sale_id) AS latest_sale, coalesce(min(s.at), '') AS created_at
        FROM invoice v
        LEFT JOIN sale s ON s.id = v.sale_id
        WHERE trim(v.customer) <> ''
        GROUP BY trim(v.customer) COLLATE NOCASE
        ORDER BY min(v.sale_id)
    );
    UPDATE sale
    SET customer_id = (
        SELECT c.id FROM invoice v
        JOIN customer c ON c.name = trim(v.customer) COLLATE NOCASE
        WHERE v.sale_id = sale.id
    ),
    customer_name = coalesce((
        SELECT v.customer FROM invoice v WHERE v.sale_id = sale.id
    ), '')
    WHERE EXISTS (SELECT 1 FROM invoice v WHERE v.sale_id = sale.id)
      AND customer_id IS NULL;
    """,
    # 40: checkout tax-exemption overrides on sales, parked carts, and pending checkouts, and per line.
    """
    ALTER TABLE sale ADD COLUMN tax_exempt INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE sale ADD COLUMN tax_exempt_reason TEXT NOT NULL DEFAULT '';
    ALTER TABLE sale ADD COLUMN tax_exempt_ref TEXT NOT NULL DEFAULT '';
    ALTER TABLE sale ADD COLUMN tax_exempt_by TEXT NOT NULL DEFAULT '';
    ALTER TABLE sale_line ADD COLUMN tax_exempt INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE sale_line ADD COLUMN tax_exempt_reason TEXT NOT NULL DEFAULT '';
    ALTER TABLE sale_line ADD COLUMN tax_exempt_ref TEXT NOT NULL DEFAULT '';
    ALTER TABLE sale_line ADD COLUMN tax_exempt_by TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_cart ADD COLUMN tax_exempt INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE parked_cart ADD COLUMN tax_exempt_reason TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_cart ADD COLUMN tax_exempt_ref TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_cart ADD COLUMN tax_exempt_by TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_line ADD COLUMN tax_exempt INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE parked_line ADD COLUMN tax_exempt_reason TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_line ADD COLUMN tax_exempt_ref TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_line ADD COLUMN tax_exempt_by TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_checkout ADD COLUMN tax_exempt INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE pending_checkout ADD COLUMN tax_exempt_reason TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_checkout ADD COLUMN tax_exempt_ref TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_checkout ADD COLUMN tax_exempt_by TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_line ADD COLUMN tax_exempt INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE pending_line ADD COLUMN tax_exempt_reason TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_line ADD COLUMN tax_exempt_ref TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_line ADD COLUMN tax_exempt_by TEXT NOT NULL DEFAULT '';
    """,
    # 41: dedicated offline append-only stored-value ledger for gift cards and store credit.
    """
    CREATE TABLE stored_value_card (
        code TEXT PRIMARY KEY CHECK (code <> ''),
        created_at TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('gift_card', 'store_credit')),
        initial_amount INTEGER NOT NULL CHECK (typeof(initial_amount) = 'integer' AND initial_amount >= 0),
        clerk TEXT NOT NULL CHECK (clerk <> ''),
        sale_id INTEGER REFERENCES sale(id),
        refund_id INTEGER REFERENCES refund(id)
    );
    CREATE TRIGGER stored_value_card_no_update BEFORE UPDATE ON stored_value_card
    BEGIN SELECT RAISE(ABORT, 'stored-value cards are never changed'); END;
    CREATE TRIGGER stored_value_card_no_delete BEFORE DELETE ON stored_value_card
    BEGIN SELECT RAISE(ABORT, 'stored-value cards are never deleted'); END;
    CREATE TRIGGER stored_value_card_no_replace BEFORE INSERT ON stored_value_card
    WHEN EXISTS (SELECT 1 FROM stored_value_card WHERE code = NEW.code)
    BEGIN SELECT RAISE(ABORT, 'stored-value cards are never replaced'); END;

    CREATE TABLE stored_value_entry (
        id INTEGER PRIMARY KEY,
        request TEXT NOT NULL UNIQUE,
        code TEXT NOT NULL REFERENCES stored_value_card(code),
        at TEXT NOT NULL,
        kind TEXT NOT NULL CHECK (kind IN ('issue', 'reload', 'redeem', 'refund_credit', 'reversal', 'adjustment', 'refund_debit')),
        amount INTEGER NOT NULL CHECK (typeof(amount) = 'integer' AND amount <> 0),
        sale_id INTEGER REFERENCES sale(id),
        refund_id INTEGER REFERENCES refund(id),
        checkout TEXT NOT NULL DEFAULT '',
        clerk TEXT NOT NULL CHECK (clerk <> ''),
        authorised_by TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        CHECK (
            (kind IN ('issue', 'reload', 'refund_credit', 'reversal') AND amount > 0)
            OR (kind IN ('redeem', 'refund_debit') AND amount < 0)
            OR (kind = 'adjustment' AND amount <> 0)
        ),
        CHECK (kind <> 'adjustment' OR (length(trim(note)) > 0 AND authorised_by <> ''))
    );
    CREATE INDEX stored_value_entry_by_code ON stored_value_entry(code, id);
    CREATE INDEX stored_value_entry_by_epoch ON stored_value_entry(CAST(strftime('%s', at) AS INTEGER));
    CREATE INDEX stored_value_entry_by_checkout ON stored_value_entry(checkout) WHERE checkout <> '';
    CREATE TRIGGER stored_value_entry_no_update BEFORE UPDATE ON stored_value_entry
    BEGIN SELECT RAISE(ABORT, 'stored-value entries are never changed'); END;
    CREATE TRIGGER stored_value_entry_no_delete BEFORE DELETE ON stored_value_entry
    BEGIN SELECT RAISE(ABORT, 'stored-value entries are never deleted'); END;
    CREATE TRIGGER stored_value_entry_no_replace BEFORE INSERT ON stored_value_entry
    WHEN EXISTS (SELECT 1 FROM stored_value_entry WHERE id = NEW.id OR request = NEW.request)
    BEGIN SELECT RAISE(ABORT, 'stored-value entries are never replaced'); END;
    CREATE TRIGGER stored_value_no_overdraw BEFORE INSERT ON stored_value_entry
    WHEN NEW.amount < 0
        AND (SELECT coalesce(sum(amount), 0) FROM stored_value_entry WHERE code = NEW.code) + NEW.amount < 0
    BEGIN SELECT RAISE(ABORT, 'stored-value balance cannot go below zero'); END;

    ALTER TABLE sale_line ADD COLUMN gift_card_code TEXT NOT NULL DEFAULT '';
    ALTER TABLE sale_line ADD COLUMN gift_card_action TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_line ADD COLUMN gift_card_code TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_line ADD COLUMN gift_card_action TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_line ADD COLUMN gift_card_code TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_line ADD COLUMN gift_card_action TEXT NOT NULL DEFAULT '';
    ALTER TABLE payment ADD COLUMN gift_card_code TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_payment ADD COLUMN gift_card_code TEXT NOT NULL DEFAULT '';
    ALTER TABLE payment_reversal ADD COLUMN gift_card_code TEXT NOT NULL DEFAULT '';
    ALTER TABLE refund_method ADD COLUMN gift_card_code TEXT NOT NULL DEFAULT '';
    ALTER TABLE day_close ADD COLUMN last_stored_value_entry INTEGER NOT NULL DEFAULT 0;
    DROP VIEW standing_payment;
    CREATE VIEW standing_payment AS
        SELECT p.sale_id, p.position, coalesce(c.new_method, p.method) AS method,
            coalesce(c.new_amount, p.applied) AS applied, coalesce(c.new_amount, p.received) AS received,
            CASE WHEN c.id IS NULL THEN p.vouchers ELSE 0 END AS vouchers,
            CASE WHEN c.id IS NULL THEN p.denomination ELSE 0 END AS denomination,
            CASE WHEN c.id IS NULL THEN p.restricted ELSE 0 END AS restricted,
            CASE WHEN c.id IS NULL THEN p.same_form ELSE 0 END AS same_form,
            CASE WHEN c.id IS NULL THEN p.gives_change ELSE 0 END AS gives_change,
            coalesce(c.id, 0) AS correction,
            p.gift_card_code
        FROM payment p LEFT JOIN payment_correction c ON c.sale_id = p.sale_id AND c.position = p.position
            AND NOT EXISTS (SELECT 1 FROM payment_correction n WHERE n.previous = c.id);
    """,
    # 42: a product sold by the piece may have a pack at its own price, or be sold in amounts with decimals. A
    # sale line and a held or unfinished basket keep what the product had, so a later change alters neither.
    """
    ALTER TABLE product ADD COLUMN pack_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE product ADD COLUMN pack_size INTEGER NOT NULL DEFAULT 0 CHECK (pack_size = 0 OR pack_size >= 2);
    ALTER TABLE product ADD COLUMN pack_price INTEGER NOT NULL DEFAULT 0 CHECK (pack_price >= 0);
    ALTER TABLE product ADD COLUMN decimals INTEGER NOT NULL DEFAULT 0 CHECK (decimals IN (0, 1));
    ALTER TABLE sale_line ADD COLUMN pack_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE sale_line ADD COLUMN pack_size INTEGER NOT NULL DEFAULT 0 CHECK (pack_size = 0 OR pack_size >= 2);
    ALTER TABLE sale_line ADD COLUMN pack_price INTEGER NOT NULL DEFAULT 0 CHECK (pack_price >= 0);
    ALTER TABLE sale_line ADD COLUMN decimals INTEGER NOT NULL DEFAULT 0 CHECK (decimals IN (0, 1));
    ALTER TABLE parked_line ADD COLUMN pack_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE parked_line ADD COLUMN pack_size INTEGER NOT NULL DEFAULT 0 CHECK (pack_size = 0 OR pack_size >= 2);
    ALTER TABLE parked_line ADD COLUMN pack_price INTEGER NOT NULL DEFAULT 0 CHECK (pack_price >= 0);
    ALTER TABLE parked_line ADD COLUMN decimals INTEGER NOT NULL DEFAULT 0 CHECK (decimals IN (0, 1));
    ALTER TABLE pending_line ADD COLUMN pack_name TEXT NOT NULL DEFAULT '';
    ALTER TABLE pending_line ADD COLUMN pack_size INTEGER NOT NULL DEFAULT 0 CHECK (pack_size = 0 OR pack_size >= 2);
    ALTER TABLE pending_line ADD COLUMN pack_price INTEGER NOT NULL DEFAULT 0 CHECK (pack_price >= 0);
    ALTER TABLE pending_line ADD COLUMN decimals INTEGER NOT NULL DEFAULT 0 CHECK (decimals IN (0, 1));
    """,
    # 43: retrofit immutability triggers onto the remaining append-only ledger and audit tables.
    # Any later migration that updates or deletes rows in these tables must drop and recreate
    # these triggers first (several earlier migrations updated `sale` and `sale_line`).
    """
    CREATE TRIGGER sale_no_update BEFORE UPDATE ON sale
    BEGIN SELECT RAISE(ABORT, 'sales are never changed'); END;
    CREATE TRIGGER sale_no_delete BEFORE DELETE ON sale
    BEGIN SELECT RAISE(ABORT, 'sales are never deleted'); END;
    CREATE TRIGGER sale_no_replace BEFORE INSERT ON sale
    WHEN EXISTS (SELECT 1 FROM sale WHERE id = NEW.id OR checkout = NEW.checkout)
    BEGIN SELECT RAISE(ABORT, 'sales are never replaced'); END;

    CREATE TRIGGER sale_line_no_update BEFORE UPDATE ON sale_line
    BEGIN SELECT RAISE(ABORT, 'sale lines are never changed'); END;
    CREATE TRIGGER sale_line_no_delete BEFORE DELETE ON sale_line
    BEGIN SELECT RAISE(ABORT, 'sale lines are never deleted'); END;
    CREATE TRIGGER sale_line_no_replace BEFORE INSERT ON sale_line
    WHEN EXISTS (SELECT 1 FROM sale_line WHERE sale_id = NEW.sale_id AND position = NEW.position)
    BEGIN SELECT RAISE(ABORT, 'sale lines are never replaced'); END;

    CREATE TRIGGER refund_no_update BEFORE UPDATE ON refund
    BEGIN SELECT RAISE(ABORT, 'refunds are never changed'); END;
    CREATE TRIGGER refund_no_delete BEFORE DELETE ON refund
    BEGIN SELECT RAISE(ABORT, 'refunds are never deleted'); END;
    CREATE TRIGGER refund_no_replace BEFORE INSERT ON refund
    WHEN EXISTS (SELECT 1 FROM refund WHERE id = NEW.id OR request = NEW.request)
    BEGIN SELECT RAISE(ABORT, 'refunds are never replaced'); END;

    CREATE TRIGGER refund_line_no_update BEFORE UPDATE ON refund_line
    BEGIN SELECT RAISE(ABORT, 'refund lines are never changed'); END;
    CREATE TRIGGER refund_line_no_delete BEFORE DELETE ON refund_line
    BEGIN SELECT RAISE(ABORT, 'refund lines are never deleted'); END;
    CREATE TRIGGER refund_line_no_replace BEFORE INSERT ON refund_line
    WHEN EXISTS (SELECT 1 FROM refund_line WHERE refund_id = NEW.refund_id AND position = NEW.position)
    BEGIN SELECT RAISE(ABORT, 'refund lines are never replaced'); END;

    CREATE TRIGGER refund_method_no_update BEFORE UPDATE ON refund_method
    BEGIN SELECT RAISE(ABORT, 'refund methods are never changed'); END;
    CREATE TRIGGER refund_method_no_delete BEFORE DELETE ON refund_method
    BEGIN SELECT RAISE(ABORT, 'refund methods are never deleted'); END;

    CREATE TRIGGER stock_movement_no_update BEFORE UPDATE ON stock_movement
    BEGIN SELECT RAISE(ABORT, 'stock movements are never changed'); END;
    CREATE TRIGGER stock_movement_no_delete BEFORE DELETE ON stock_movement
    BEGIN SELECT RAISE(ABORT, 'stock movements are never deleted'); END;
    CREATE TRIGGER stock_movement_no_replace BEFORE INSERT ON stock_movement
    WHEN EXISTS (SELECT 1 FROM stock_movement WHERE id = NEW.id)
    BEGIN SELECT RAISE(ABORT, 'stock movements are never replaced'); END;

    CREATE TRIGGER catalog_audit_no_update BEFORE UPDATE ON catalog_audit
    BEGIN SELECT RAISE(ABORT, 'catalog audit records are never changed'); END;
    CREATE TRIGGER catalog_audit_no_delete BEFORE DELETE ON catalog_audit
    BEGIN SELECT RAISE(ABORT, 'catalog audit records are never deleted'); END;
    CREATE TRIGGER catalog_audit_no_replace BEFORE INSERT ON catalog_audit
    WHEN EXISTS (SELECT 1 FROM catalog_audit WHERE id = NEW.id OR proposal_id = NEW.proposal_id)
    BEGIN SELECT RAISE(ABORT, 'catalog audit records are never replaced'); END;
    """,
    # 44: ordering index for stored-value card listing and trigger-maintained liability/balance summaries.
    """
    CREATE INDEX stored_value_card_by_created ON stored_value_card(created_at DESC, code ASC);

    CREATE TABLE stored_value_totals (
        id INTEGER PRIMARY KEY CHECK (id = 1),
        total_liability INTEGER NOT NULL DEFAULT 0,
        last_entry_id INTEGER NOT NULL DEFAULT 0
    );
    INSERT INTO stored_value_totals (id, total_liability, last_entry_id)
    SELECT 1, coalesce(sum(amount), 0), coalesce(max(id), 0)
    FROM stored_value_entry;

    CREATE TABLE stored_value_balance (
        code TEXT PRIMARY KEY REFERENCES stored_value_card(code),
        balance INTEGER NOT NULL DEFAULT 0
    ) WITHOUT ROWID;
    INSERT INTO stored_value_balance (code, balance)
    SELECT code, coalesce(sum(amount), 0)
    FROM stored_value_entry
    GROUP BY code;

    CREATE TRIGGER stored_value_entry_after_insert AFTER INSERT ON stored_value_entry
    BEGIN
        UPDATE stored_value_totals
        SET total_liability = total_liability + NEW.amount,
            last_entry_id = max(last_entry_id, NEW.id)
        WHERE id = 1;
        INSERT INTO stored_value_balance (code, balance)
        VALUES (NEW.code, NEW.amount)
        ON CONFLICT(code) DO UPDATE SET balance = balance + excluded.balance;
    END;
    """,
    """
    -- An automatic rowid can appear as -1 before insertion. Check that
    -- reserved value after allocation so existing -1 rows cannot block appends.
    -- Keep automatic rowids nonnegative even with only negative legacy
    -- ids. No transaction data or references use these implicit rowids.
    DROP TRIGGER refund_method_no_update;
    UPDATE refund_method SET rowid = 0
    WHERE rowid = (SELECT max(rowid) FROM refund_method) AND rowid < 0;
    CREATE TRIGGER refund_method_no_update BEFORE UPDATE ON refund_method
    BEGIN SELECT RAISE(ABORT, 'refund methods are never changed'); END;
    CREATE TRIGGER refund_method_reserved_rowid AFTER INSERT ON refund_method
    WHEN NEW.rowid < 0
    BEGIN SELECT RAISE(ABORT, 'reserved ledger rowid'); END;
    CREATE TRIGGER refund_method_no_replace BEFORE INSERT ON refund_method
    WHEN (NEW.rowid <> -1 AND EXISTS (SELECT 1 FROM refund_method WHERE rowid = NEW.rowid))
    BEGIN SELECT RAISE(ABORT, 'refund methods are never replaced'); END;

    -- An automatic rowid can appear as -1 before insertion. Check that
    -- reserved value after allocation so existing -1 rows cannot block appends.
    -- Keep automatic rowids nonnegative even with only negative legacy
    -- ids. No transaction data or references use these implicit rowids.
    DROP TRIGGER payout_receipt_no_update;
    UPDATE payout_receipt SET rowid = 0
    WHERE rowid = (SELECT max(rowid) FROM payout_receipt) AND rowid < 0;
    CREATE TRIGGER payout_receipt_no_update BEFORE UPDATE ON payout_receipt
    BEGIN SELECT RAISE(ABORT, 'payouts are never changed'); END;
    CREATE TRIGGER payout_receipt_reserved_rowid AFTER INSERT ON payout_receipt
    WHEN NEW.rowid < 0
    BEGIN SELECT RAISE(ABORT, 'reserved ledger rowid'); END;
    CREATE TRIGGER payout_receipt_no_replace BEFORE INSERT ON payout_receipt
    WHEN (NEW.rowid <> -1 AND EXISTS (SELECT 1 FROM payout_receipt WHERE rowid = NEW.rowid))
      OR EXISTS (SELECT 1 FROM payout_receipt WHERE payout_id = NEW.payout_id AND movement_id = NEW.movement_id)
    BEGIN SELECT RAISE(ABORT, 'payout receipts are never replaced'); END;
    """,
    """
    CREATE TABLE payout_limit_owner (
        payout_id INTEGER PRIMARY KEY REFERENCES payout(id),
        name TEXT NOT NULL
    );
    INSERT INTO payout_limit_owner SELECT id, authorised_by FROM payout;
    CREATE TRIGGER payout_record_owner AFTER INSERT ON payout
    BEGIN
        INSERT INTO payout_limit_owner(payout_id, name) VALUES (NEW.id, NEW.authorised_by);
    END;
    CREATE INDEX payout_limit_by_name ON payout_limit_owner(name);
    """,
    """
    ALTER TABLE customer ADD COLUMN latest_sale INTEGER NOT NULL DEFAULT 0;
    UPDATE customer SET latest_sale = coalesce((SELECT max(id) FROM sale WHERE customer_id = customer.id), 0);
    CREATE INDEX customer_recent ON customer(active, latest_sale DESC, name COLLATE NOCASE);
    CREATE TRIGGER customer_note_sale AFTER INSERT ON sale WHEN NEW.customer_id IS NOT NULL
    BEGIN
        UPDATE customer SET latest_sale = NEW.id WHERE id = NEW.customer_id AND latest_sale < NEW.id;
    END;
    """,
    # 48: trigger-maintained index of unpaid received stock movements for payout picking.
    """
    CREATE TABLE unpaid_stock_receipt (
        movement_id INTEGER PRIMARY KEY REFERENCES stock_movement(id)
    );
    INSERT INTO unpaid_stock_receipt (movement_id)
    SELECT m.id
    FROM stock_movement m
    WHERE m.kind = 'received'
      AND NOT EXISTS (
          SELECT 1 FROM payout_receipt l
          WHERE l.movement_id = m.id
            AND NOT EXISTS (SELECT 1 FROM payout r WHERE r.reverses = l.payout_id)
      );
    CREATE TRIGGER unpaid_stock_receipt_on_receive AFTER INSERT ON stock_movement
    WHEN NEW.kind = 'received'
    BEGIN
        INSERT INTO unpaid_stock_receipt (movement_id) VALUES (NEW.id);
    END;
    CREATE TRIGGER unpaid_stock_receipt_on_pay AFTER INSERT ON payout_receipt
    WHEN NOT EXISTS (SELECT 1 FROM payout r WHERE r.reverses = NEW.payout_id)
    BEGIN
        DELETE FROM unpaid_stock_receipt WHERE movement_id = NEW.movement_id;
    END;
    CREATE TRIGGER unpaid_stock_receipt_on_reverse AFTER INSERT ON payout
    WHEN NEW.reverses IS NOT NULL
    BEGIN
        INSERT OR IGNORE INTO unpaid_stock_receipt (movement_id)
        SELECT movement_id FROM payout_receipt WHERE payout_id = NEW.reverses;
    END;
    """,
)


class WrongKey(Exception):
    pass


class StaleLog(Exception):
    """The write-ahead log beside the database belongs to another copy of it."""


class DamagedLog(Exception):
    """The database reads cleanly neither with the log beside it nor without."""


class UncheckedLog(Exception):
    """The log beside the database could not be checked, so neither file was touched."""


class DamagedDatabase(RuntimeError):
    """The database failed its startup integrity check."""


BUSY_TIMEOUT_MS = 5000
JOURNAL_SIZE_LIMIT = 64 * 1024 * 1024  # 64 MiB cap on retained WAL size
MAX_PRE_MIGRATION_BACKUPS = 2


def _casefold_compare(left: str, right: str) -> int:
    a, b = left.casefold(), right.casefold()
    return (a > b) - (a < b)


def open_encrypted(target: Path | str, key: bytes, *, mode: str | None = None) -> Connection:
    """Open a SQLCipher connection with key, untrusted schema mode, in-memory temp storage, and busy timeout."""
    validate_key(key)
    if mode is not None:
        connection = sqlcipher.connect(f"file:{quote(str(target))}?mode={mode}", isolation_level=None, uri=True)
    else:
        connection = sqlcipher.connect(str(target), isolation_level=None)
    try:
        # A raw key: the hex form skips key stretching, which random bytes do not need.
        connection.execute(f"PRAGMA key = \"x'{key.hex()}'\"")
        connection.execute("PRAGMA trusted_schema = OFF")
        connection.execute("PRAGMA temp_store = MEMORY")
        connection.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
        connection.create_collation("CASEFOLD", _casefold_compare)
    except BaseException:
        connection.close()
        raise
    return connection


def close_database(connection: Connection) -> None:
    """Run best-effort query planner maintenance and WAL truncation before closing."""
    log = logging.getLogger(__name__)
    try:
        try:
            # Never block till shutdown waiting on a busy background reader.
            connection.execute("PRAGMA busy_timeout = 0")
        except sqlcipher.ProgrammingError:
            return  # already closed
        except sqlcipher.Error as error:
            log.warning("could not clear busy_timeout before closing database: %s", error)
        try:
            connection.execute("PRAGMA optimize")
        except sqlcipher.Error as error:
            log.warning("PRAGMA optimize failed while closing database: %s", error)
        try:
            row = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            if row and row[0]:
                log.warning(
                    "WAL checkpoint did not complete while closing database (busy=%s, log=%s, checkpointed=%s)",
                    row[0],
                    row[1],
                    row[2],
                )
        except sqlcipher.Error as error:
            log.warning("WAL checkpoint failed while closing database: %s", error)
    finally:
        connection.close()


def maintain_database(connection: Connection) -> None:
    """Run best-effort query planner maintenance and passive WAL checkpointing on an active connection."""
    log = logging.getLogger(__name__)
    try:
        connection.execute("PRAGMA optimize")
    except sqlcipher.Error as error:
        log.warning("PRAGMA optimize failed during database maintenance: %s", error)
    try:
        row = connection.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        if row is not None:
            busy, log_frames, checkpointed = row
            if busy or (log_frames > 0 and checkpointed < log_frames):
                log.warning(
                    "WAL checkpoint did not complete during database maintenance (busy=%s, log=%s, checkpointed=%s)",
                    busy,
                    log_frames,
                    checkpointed,
                )
    except sqlcipher.Error as error:
        log.warning("WAL checkpoint failed during database maintenance: %s", error)


def _log_of(path: Path) -> Path:
    return path.with_name(f"{path.name}-wal")


CHECK = ".napos-logcheck-"  # names the folders the check copies into


def _read_copy(path: Path, key: bytes, with_log: bool) -> str:
    """Read every page of a private copy: "ok", "damaged", or "unreadable" when it cannot be opened."""
    prefix = f"{path.name}{CHECK}"
    # A file something else holds open on Windows cannot be removed yet; the next check tries again.
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=prefix, ignore_cleanup_errors=True) as folder:
        copy = Path(folder) / path.name
        shutil.copyfile(path, copy)
        if with_log:
            shutil.copyfile(_log_of(path), _log_of(copy))
        reader = open_encrypted(copy, key)
        try:
            reader.execute("SELECT count(*) FROM sqlite_master").fetchone()
            reader.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            return "damaged" if reader.execute("PRAGMA cipher_integrity_check").fetchall() else "ok"
        except sqlcipher.OperationalError:
            raise  # a busy or failing disk says nothing about the log
        except sqlcipher.DatabaseError as error:
            # As in connect: only this message can mean the key. A damaged page raises another.
            return "unreadable" if "file is not a database" in str(error) else "damaged"
        finally:
            reader.close()


def _remove_old_checks(path: Path) -> None:
    """Remove the copies a check left behind when it was killed. Each can be as large as the database."""
    left = re.compile(rf"{re.escape(path.name + CHECK)}[a-z0-9_]{{8}}")  # as tempfile names them
    copies = {path.name, f"{path.name}-wal", f"{path.name}-shm"}
    try:
        folders = list(path.parent.iterdir())
    except OSError as error:  # it only costs space
        logging.getLogger(__name__).warning("old copies could not be removed: %s", error)
        return
    for folder in folders:
        try:
            if not left.fullmatch(folder.name) or folder.is_symlink() or not folder.is_dir():
                continue
            # Anything else in it was put there by someone, so it is theirs.
            if all(file.name in copies and file.is_file() and not file.is_symlink() for file in folder.iterdir()):
                shutil.rmtree(folder, ignore_errors=True)
                if folder.exists():
                    logging.getLogger(__name__).warning("an old copy could not be removed: %s", folder)
        except OSError as error:
            logging.getLogger(__name__).warning("an old copy could not be removed: %s: %s", folder, error)


def _check_log(path: Path, key: bytes) -> None:
    """Refuse a write-ahead log left by another copy of the database, before anything is written.

    A backup put back over a till that stopped unexpectedly leaves the old log beside it. Opening the two
    would write the old pages into the backup and empty the log, losing what is in both. So both are tried on
    a copy: a log that a crash or a power cut left reads cleanly there, and holds sales that must be kept.
    Without a copy there is no telling the two apart, so where one cannot be made nothing is opened.
    """
    _remove_old_checks(path)  # whether or not there is a log to check this time
    log = _log_of(path)
    if not path.is_file() or not path.stat().st_size or not log.is_file() or not log.stat().st_size:
        return
    try:
        together = _read_copy(path, key, with_log=True)
        if together == "ok":
            return
        alone = _read_copy(path, key, with_log=False)
    except (OSError, sqlcipher.OperationalError) as error:
        # The copy grows by up to the size of the log again while the log is written into it.
        needed = (path.stat().st_size + 2 * log.stat().st_size) // 1_000_000 + 1
        raise UncheckedLog(
            f"{log.name} beside {path} could not be checked: {error}. The check works on a copy, which needs about"
            f" {needed} MB free in {path.parent}. It was not opened and nothing was changed. Free some space and"
            f" try again. Do not delete {log.name}: it may hold sales. If space is not the reason and a"
            f" backup was just put back, move {log.name} and {path.name}-shm to another folder and keep them."
        ) from error
    if alone == "ok":
        raise StaleLog(
            f"{log.name} beside {path} does not belong to it, as when a backup is put back over a till that"
            f" stopped unexpectedly. Nothing was changed. Move {log.name} and {path.name}-shm to another folder"
            " and try again. Keep them: they may hold sales."
        )
    if together == alone == "unreadable":
        raise WrongKey(f"{path} cannot be read with this key")
    raise DamagedLog(
        f"{path} does not read cleanly, either with {log.name} beside it or without. Nothing was changed. Keep"
        f" {log.name}: it may hold sales that can be recovered. Before anything else, copy {path.name}, {log.name}"
        f" and {path.name}-shm together to another drive, and delete nothing. Only then put back a backup, after"
        " moving those three out of this folder."
    )


def _lock_for_check(folder: Path) -> FolderLock | None:
    """Hold the folder of a closed till, marked as being checked. None where a running till holds it."""
    try:
        lock = FolderLock(folder)
    except TillInUse:
        if marked(folder, OPEN):
            return None
        raise
    try:
        lock.mark(CHECKING)
    except BaseException:
        lock.release()
        raise
    return lock


@contextmanager
def _check_log_of_closed_till(path: Path, key: bytes) -> Iterator[None]:
    """Hold a closed till while a backup reads it, and first check any log beside it.

    It is held until the block ends, so that none starts while its files are being read, or clears away the
    export being made beside them. A running till's log is its own, and the two files copied while it writes
    may not match each other. A holder of the folder that has not said it is running may not have checked
    yet, and reading the files then could write a log left by another copy into the database.
    """
    if not path.is_file():  # nothing to read, which opening it will say
        yield
        return
    log = _log_of(path)
    logged = log.is_file() and log.stat().st_size > 0  # an empty one holds nothing to write into the database
    folder = path.parent
    try:
        lock = _lock_for_check(folder)
    except TillInUse as error:
        raise TillInUse(
            f"The backup was not made: the till in {folder} is starting, or another backup is checking it, or the"
            " till is running but could not mark itself open. Try the backup again shortly; if it is refused"
            " again, close the till first."
        ) from error
    except OSError as error:
        what = f"{log.name} beside {path}" if logged else str(path)
        unchecked = f" Do not delete {log.name}: it may hold sales." if logged else ""
        raise UncheckedLog(
            f"The backup was not made: {what} could not be checked, because {error}. Nothing was changed.{unchecked}"
        ) from error
    if lock is None:
        yield
        return
    try:
        if logged:
            try:
                _check_log(path, key)
            except (StaleLog, DamagedLog, UncheckedLog, WrongKey) as error:
                raise type(error)(f"No backup was written. {error}") from error
        yield
    finally:
        lock.release()


def connect(path: Path, key: bytes) -> Connection:
    """Open the database, creating it if needed, and apply any migrations."""
    validate_key(key)
    is_memory = str(path) == ":memory:"
    if not is_memory:
        _check_log(path, key)
    connection = open_encrypted(path, key)
    try:
        if not connection.execute("PRAGMA cipher_version").fetchone():
            raise RuntimeError("this database library cannot encrypt")
        try:
            connection.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlcipher.DatabaseError as error:
            # Only this message means the key: a busy or failing disk must not look like a wrong one.
            if "file is not a database" not in str(error):
                raise
            raise WrongKey(f"{path} cannot be read with this key") from error
        if not is_memory:
            try:
                quick_check = connection.execute("PRAGMA quick_check").fetchall()
            except sqlcipher.OperationalError:
                raise
            except sqlcipher.DatabaseError as error:
                raise DamagedDatabase(f"{path} failed integrity check: {error}") from error
            if quick_check != [("ok",)]:
                details = "; ".join(str(row[0]) for row in quick_check) or "unknown error"
                raise DamagedDatabase(f"{path} failed integrity check: {details}")
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute(f"PRAGMA journal_size_limit = {JOURNAL_SIZE_LIMIT}")
        connection.execute("PRAGMA synchronous = FULL")
        connection.execute("PRAGMA foreign_keys = ON")
        _migrate(connection, path, key)
        try:
            connection.execute("PRAGMA optimize(0x10002)")
        except sqlcipher.Error as error:
            logging.getLogger(__name__).warning(
                "PRAGMA optimize(0x10002) failed on connect; falling back to PRAGMA optimize: %s",
                error,
            )
            try:
                connection.execute("PRAGMA optimize")
            except sqlcipher.Error as fallback_error:
                logging.getLogger(__name__).warning("PRAGMA optimize fallback failed on connect: %s", fallback_error)
    except BaseException:
        connection.close()
        raise
    return connection


def _prune_pre_migration_backups(path: Path, current: Path) -> None:
    """Preserve this upgrade snapshot and the newest previous snapshots by modification time."""
    pattern = re.compile(rf"{re.escape(path.name)}\.before-(\d+)-from-(\d+)")
    log = logging.getLogger(__name__)
    try:
        entries = list(path.parent.iterdir())
    except OSError as error:
        log.warning("old pre-migration backups could not be listed: %s", error)
        return
    backups: list[tuple[int, Path]] = []
    for entry in entries:
        match = pattern.fullmatch(entry.name)
        if match is None or entry == current:
            continue
        try:
            if entry.is_symlink() or not entry.is_file():
                continue
            mtime_ns = entry.stat().st_mtime_ns
        except OSError as error:
            log.warning("an old pre-migration backup could not be inspected: %s: %s", entry, error)
            continue
        backups.append((mtime_ns, entry))
    backups.sort(reverse=True)
    for _, old_backup in backups[MAX_PRE_MIGRATION_BACKUPS - 1 :]:
        try:
            old_backup.unlink()
        except OSError as error:
            log.warning("an old pre-migration backup could not be removed: %s: %s", old_backup, error)


def _migrate(connection: Connection, path: Path, key: bytes) -> None:
    version = connection.execute("PRAGMA user_version").fetchone()[0]
    if version > len(MIGRATIONS):
        raise RuntimeError("this database was made by a newer version")
    snapshot = path.with_name(f"{path.name}.before-{len(MIGRATIONS)}-from-{version}")
    is_file_upgrade = str(path) != ":memory:" and 0 < version < len(MIGRATIONS)
    if is_file_upgrade:
        clear_partials(path.parent, rf"{re.escape(path.name)}\.before-\d+-from-\d+")
        # One copy per step, refreshed on each try, so a failing upgrade cannot fill the disk.
        backup(connection, snapshot, key, replace=True)
    for number in range(version, len(MIGRATIONS)):
        with transaction(connection):
            for statement in _statements(MIGRATIONS[number]):
                connection.execute(statement)
            if number + 1 == len(MIGRATIONS):
                violations = connection.execute("PRAGMA foreign_key_check")
                counts = Counter(str(row[0]) for row in violations)
                if counts:
                    summary = ", ".join(f"{table} ({count})" for table, count in sorted(counts.items()))
                    raise DamagedDatabase(f"{path} failed foreign key check after upgrade: {summary}")
            connection.execute(f"PRAGMA user_version = {number + 1}")
    if is_file_upgrade:
        _prune_pre_migration_backups(path, snapshot)


def _statements(script: str) -> Iterator[str]:
    """Split a migration into statements, keeping a trigger's body in one piece."""
    statement = ""
    for part in script.split(";"):
        statement += part + ";"
        if sqlite3.complete_statement(statement):
            if statement.strip(" \n;"):
                yield statement
            statement = ""
    if statement.strip(" \n;"):
        raise ValueError("a migration ends in the middle of a statement")


_savepoint_ids = itertools.count(1)


@contextmanager
def transaction(connection: Connection) -> Iterator[None]:
    """All of it is written, or none of it."""
    if connection.in_transaction:
        savepoint = f"napos_sp_{next(_savepoint_ids)}"
        connection.execute(f"SAVEPOINT {savepoint}")
        try:
            yield
            connection.execute(f"RELEASE SAVEPOINT {savepoint}")
        except BaseException:
            if connection.in_transaction:
                connection.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
                connection.execute(f"RELEASE SAVEPOINT {savepoint}")
            raise
        return
    connection.execute("BEGIN IMMEDIATE")
    try:
        yield
        connection.execute("COMMIT")
    except BaseException:
        # SQLite may have rolled back already, as on a full disk; keep the real error.
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def like_pattern(text: str) -> str:
    """Escape SQLite LIKE wildcards with `\\` and wrap `text` for substring matching."""
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _sales_in(connection: Connection) -> int:
    if not connection.execute("SELECT 1 FROM sqlite_master WHERE name = 'sale'").fetchone():
        return 0
    return int(connection.execute("SELECT count(*) FROM sale").fetchone()[0])


class _BackupCheckStatus(Enum):
    VALID = "valid"
    MISSING = "missing"
    CORRUPT = "corrupt"
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True)
class _BackupCheckResult:
    status: _BackupCheckStatus
    file_id: FileIdentity | None = None
    mtime_ns: int | None = None
    ctime_ns: int | None = None
    size: int | None = None
    sales: int | None = None
    error: Exception | None = None


def _stat_signature(info: os.stat_result) -> tuple[int, int, int]:
    """Return metadata signature `(size, mtime_ns, ctime_ns)` to detect in-place rewrites during readback."""
    return (info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _readback_baseline(pinned: PinnedDirectory, entry_name: str, file_id: FileIdentity) -> FileMetadata:
    """Return metadata bound to the active readback snapshot, verifying `entry_name` still matches it."""
    snapshot_metadata = pinned.last_readback_metadata
    info = pinned._verify_file_metadata(entry_name, file_id, snapshot_metadata, check_ctime=True)
    if snapshot_metadata is not None:
        return snapshot_metadata
    return FileMetadata(size=info.st_size, mtime_ns=info.st_mtime_ns, ctime_ns=info.st_ctime_ns)


def _verify_pinned_backup(pinned: PinnedDirectory, entry_name: str, key: bytes) -> _BackupCheckResult:
    """Verify `entry_name` via `pinned`, distinguishing valid, missing, definitively corrupt, and inconclusive."""
    try:
        pinned.verify()
    except OSError as error:
        return _BackupCheckResult(_BackupCheckStatus.INCONCLUSIVE, error=error)
    try:
        pinned.lstat(entry_name)
    except FileNotFoundError as error:
        return _BackupCheckResult(_BackupCheckStatus.MISSING, error=error)
    except OSError as error:
        return _BackupCheckResult(_BackupCheckStatus.INCONCLUSIVE, error=error)
    try:
        with pinned.verified_readback(entry_name) as (readback_path, file_id):
            baseline = _readback_baseline(pinned, entry_name, file_id)
            try:
                _, sales = check_copy(readback_path, key)
            except RuntimeError as error:
                post_info = pinned._verify_file_metadata(entry_name, file_id, baseline, check_ctime=True)
                return _BackupCheckResult(
                    _BackupCheckStatus.CORRUPT,
                    file_id=file_id,
                    mtime_ns=post_info.st_mtime_ns,
                    ctime_ns=post_info.st_ctime_ns,
                    size=post_info.st_size,
                    error=error,
                )
            post_info = pinned._verify_file_metadata(entry_name, file_id, baseline, check_ctime=True)
            return _BackupCheckResult(
                _BackupCheckStatus.VALID,
                file_id=file_id,
                mtime_ns=post_info.st_mtime_ns,
                ctime_ns=post_info.st_ctime_ns,
                size=post_info.st_size,
                sales=sales,
            )
    except FileNotFoundError as error:
        try:
            pinned.verify()
            pinned.lstat(entry_name)
        except FileNotFoundError:
            return _BackupCheckResult(_BackupCheckStatus.MISSING, error=error)
        except OSError as verify_error:
            return _BackupCheckResult(_BackupCheckStatus.INCONCLUSIVE, error=verify_error)
        return _BackupCheckResult(_BackupCheckStatus.INCONCLUSIVE, error=error)
    except (OSError, WrongKey, sqlcipher.Error) as error:
        return _BackupCheckResult(_BackupCheckStatus.INCONCLUSIVE, error=error)


def _unlink_verified_rollback(
    pinned: PinnedDirectory,
    folder: Path,
    candidate: str,
    expected_id: FileIdentity | None,
    log: logging.Logger,
    label: str,
    *,
    expected_metadata: FileMetadata | None = None,
) -> bool:
    """Unlink `candidate` only if its verified `FileIdentity` (and optional metadata) still match."""
    if expected_id is None:
        log.warning(
            "%s rollback copy %s has no established identity; preserving it",
            label,
            folder / candidate,
        )
        return False
    try:
        return pinned.unlink_verified(
            candidate,
            expected_id,
            expected_metadata=expected_metadata,
            check_ctime=True,
            missing_ok=True,
        )
    except OSError as error:
        log.warning("%s rollback copy %s could not be removed: %s", label, folder / candidate, error)
        return False


def _destination_state_unchanged(
    pinned: PinnedDirectory,
    target: str,
    target_check: _BackupCheckResult,
    folder: Path,
    log: logging.Logger,
) -> bool:
    """Confirm `target` is still in the exact MISSING or CORRUPT state observed before reading rollbacks."""
    if target_check.status is _BackupCheckStatus.MISSING:
        try:
            pinned.lstat(target)
        except FileNotFoundError:
            return True
        except OSError as error:
            log.warning(
                "destination %s could not be rechecked before rollback restore (%s); stopping recovery",
                folder / target,
                error,
            )
            return False
        log.warning(
            "destination %s appeared before rollback restore; stopping recovery",
            folder / target,
        )
        return False
    if target_check.status is _BackupCheckStatus.CORRUPT:
        if target_check.file_id is None:
            log.warning(
                "corrupt destination %s has no established identity; stopping recovery",
                folder / target,
            )
            return False
        try:
            pinned.verify_file(target, target_check.file_id)
            current_info = pinned.lstat(target)
        except OSError as error:
            log.warning(
                "destination %s changed before rollback restore (%s); stopping recovery",
                folder / target,
                error,
            )
            return False
        if (
            (target_check.size is not None and current_info.st_size != target_check.size)
            or (target_check.mtime_ns is not None and current_info.st_mtime_ns != target_check.mtime_ns)
            or (target_check.ctime_ns is not None and current_info.st_ctime_ns != target_check.ctime_ns)
        ):
            log.warning(
                "destination %s changed before rollback restore; stopping recovery",
                folder / target,
            )
            return False
        return True
    if target_check.status is _BackupCheckStatus.VALID:
        if target_check.file_id is None:
            log.warning(
                "verified destination %s has no established identity; stopping rollback cleanup",
                folder / target,
            )
            return False
        try:
            pinned.verify_file(target, target_check.file_id)
            current_info = pinned.lstat(target)
        except OSError as error:
            log.warning(
                "verified destination %s disappeared or changed during rollback cleanup (%s); preserving remaining rollback copies",
                folder / target,
                error,
            )
            return False
        if (
            (target_check.size is not None and current_info.st_size != target_check.size)
            or (target_check.mtime_ns is not None and current_info.st_mtime_ns != target_check.mtime_ns)
            or (target_check.ctime_ns is not None and current_info.st_ctime_ns != target_check.ctime_ns)
        ):
            log.warning(
                "verified destination %s changed during rollback cleanup; preserving remaining rollback copies",
                folder / target,
            )
            return False
        return True
    return False


def _cleanup_owned_restored_target(
    pinned: PinnedDirectory,
    target: str,
    expected_id: FileIdentity,
    folder: Path,
    log: logging.Logger,
    stage: str,
    error: FileIdentityMismatchError,
) -> None:
    """Remove `target` after a mismatch only if its file identity still belongs to this recovery operation."""
    try:
        removed = pinned.unlink_verified(target, expected_id, missing_ok=True)
    except FileIdentityMismatchError as identity_error:
        log.warning(
            "restored rollback %s failed %s check (%s) and its identity no longer belongs to recovery (%s); preserving destination",
            folder / target,
            stage,
            error,
            identity_error,
        )
        return
    except (OSError, ValueError) as cleanup_error:
        log.warning(
            "restored rollback %s failed %s check (%s) and could not confirm ownership before removal (%s); preserving destination",
            folder / target,
            stage,
            error,
            cleanup_error,
        )
        return
    if removed:
        log.warning(
            "restored rollback %s failed %s metadata check (%s); removed damaged entry owned by recovery",
            folder / target,
            stage,
            error,
        )
        try:
            pinned.sync()
        except (OSError, ValueError) as sync_error:
            log.warning(
                "could not sync directory after removing damaged restored entry %s: %s",
                folder / target,
                sync_error,
            )


def _handle_restored_target_mismatch(
    pinned: PinnedDirectory,
    target: str,
    expected_id: FileIdentity,
    key: bytes,
    folder: Path,
    log: logging.Logger,
    stage: str,
    error: FileIdentityMismatchError,
    *,
    restored_metadata: FileMetadata | None = None,
) -> FileMetadata | None:
    """Revalidate `target` content after a same-identity metadata mismatch; preserve foreign, valid, or inconclusive entries and remove only confirmed damaged owned entries."""
    try:
        pinned.verify_file(target, expected_id)
    except FileIdentityMismatchError as identity_error:
        log.warning(
            "restored rollback %s failed %s check (%s) and its identity no longer belongs to recovery (%s); preserving destination",
            folder / target,
            stage,
            error,
            identity_error,
        )
        return None
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as verify_error:
        log.warning(
            "restored rollback %s failed %s check (%s) and ownership could not be reconfirmed (%s); preserving destination",
            folder / target,
            stage,
            error,
            verify_error,
        )
        return None

    recheck = _verify_pinned_backup(pinned, target, key)
    if recheck.status is _BackupCheckStatus.VALID:
        log.warning(
            "restored verified backup %s had metadata change during %s check (%s), "
            "but content revalidation succeeded; preserving restored entry",
            folder / target,
            stage,
            error,
        )
        if (
            restored_metadata is not None
            and recheck.file_id == expected_id
            and recheck.size == restored_metadata.size
            and recheck.mtime_ns == restored_metadata.mtime_ns
        ):
            return FileMetadata(
                size=recheck.size,
                mtime_ns=recheck.mtime_ns,
                ctime_ns=recheck.ctime_ns,
            )
        return None
    if recheck.status is _BackupCheckStatus.INCONCLUSIVE and not isinstance(recheck.error, WrongKey):
        log.warning(
            "restored verified backup %s failed %s metadata check (%s) and content "
            "revalidation was inconclusive (%s); preserving restored entry",
            folder / target,
            stage,
            error,
            recheck.error,
        )
        return None
    if recheck.file_id is not None and recheck.file_id != expected_id:
        log.warning(
            "restored rollback %s failed %s check (%s) and its identity no longer belongs to recovery; preserving destination",
            folder / target,
            stage,
            error,
        )
        return None
    _cleanup_owned_restored_target(pinned, target, expected_id, folder, log, stage, error)
    return None


def _publish_restored_rollback(
    pinned: PinnedDirectory,
    candidate: str,
    target: str,
    expected_id: FileIdentity,
    target_check: _BackupCheckResult,
    folder: Path,
    key: bytes,
    log: logging.Logger,
    *,
    expected_metadata: FileMetadata | None = None,
) -> FileMetadata | None:
    """Publish verified rollback `candidate` to `target`, preserving `target` if its identity no longer belongs to recovery."""
    if not pinned.supports_transactional_publish:
        log.warning(
            "rollback copy %s cannot be restored transactionally; preserving it",
            folder / candidate,
        )
        return None
    replaced = False
    verified = False
    try:
        pinned._verify_file_metadata(candidate, expected_id, expected_metadata, check_ctime=True)
        if not _destination_state_unchanged(pinned, target, target_check, folder, log):
            return None
        if target_check.status is _BackupCheckStatus.MISSING:
            pinned._promote_exclusive(candidate, target)
        else:
            if target_check.file_id is None or target_check.size is None or target_check.mtime_ns is None:
                log.warning(
                    "corrupt destination %s has incomplete verification metadata; stopping recovery",
                    folder / target,
                )
                return None
            target_metadata = FileMetadata(
                size=target_check.size,
                mtime_ns=target_check.mtime_ns,
                ctime_ns=target_check.ctime_ns,
            )
            pinned._replace_verified_corrupt_target(
                candidate,
                target,
                target_check.file_id,
                target_metadata,
                expected_id,
            )
        replaced = True
        restored_info = pinned._verify_file_metadata(target, expected_id, expected_metadata, check_ctime=False)
        verified = True
    except FileExistsError:
        log.warning(
            "destination %s appeared concurrently before rollback restore; preserving both destination and rollback %s",
            folder / target,
            folder / candidate,
        )
        return None
    except FileIdentityMismatchError as error:
        if replaced and not verified:
            _handle_restored_target_mismatch(pinned, target, expected_id, key, folder, log, "post-replace", error)
        else:
            log.warning("a rollback copy could not be restored for %s: %s", folder / target, error)
        return None
    except (OSError, ValueError) as error:
        if replaced and not verified:
            log.warning(
                "restored rollback %s had inconclusive post-replace verification (%s); preserving restored entry",
                folder / target,
                error,
            )
        else:
            log.warning("a rollback copy could not be restored for %s: %s", folder / target, error)
        if isinstance(error, ValueError):
            raise
        return None
    restored_metadata = FileMetadata(
        size=restored_info.st_size,
        mtime_ns=restored_info.st_mtime_ns,
        ctime_ns=restored_info.st_ctime_ns,
    )
    try:
        pinned.sync()
    except OSError as sync_error:
        log.warning(
            "restored verified backup %s could not be synced to disk: %s",
            folder / target,
            sync_error,
        )
        return None
    try:
        pinned._verify_file_metadata(target, expected_id, restored_metadata, check_ctime=True)
    except FileIdentityMismatchError as post_sync_error:
        return _handle_restored_target_mismatch(
            pinned,
            target,
            expected_id,
            key,
            folder,
            log,
            "post-sync",
            post_sync_error,
            restored_metadata=restored_metadata,
        )
    except (OSError, ValueError) as post_sync_error:
        log.warning(
            "restored verified backup %s could not be reconfirmed after directory sync (%s); preserving restored entry and remaining rollback copies",
            folder / target,
            post_sync_error,
        )
        return None
    return restored_metadata


def _cleanup_obsolete_rollbacks(
    pinned: PinnedDirectory,
    target: str,
    target_check: _BackupCheckResult,
    folder: Path,
    key: bytes,
    candidates: list[tuple[int, str]],
    log: logging.Logger,
) -> None:
    """Remove obsolete or definitively corrupt rollback copies while preserving unresolved, replaced, or newer candidates."""
    assert target_check.mtime_ns is not None
    target_mtime_ns = target_check.mtime_ns
    target_sales = target_check.sales
    changed = False
    for _candidate_mtime_ns, candidate in candidates:
        try:
            pinned.verify()
            pinned.lstat(candidate)
        except FileNotFoundError:
            continue
        except OSError as error:
            log.warning(
                "rollback copy %s could not be verified (%s); preserving it",
                folder / candidate,
                error,
            )
            continue

        unlink_after_close: tuple[FileIdentity, FileMetadata, str] | None = None
        stop_cleanup = False
        try:
            with pinned.verified_readback(candidate) as (readback_path, file_id):
                baseline = _readback_baseline(pinned, candidate, file_id)
                try:
                    _, sales = check_copy(readback_path, key)
                except RuntimeError:
                    post_info = pinned._verify_file_metadata(candidate, file_id, baseline, check_ctime=True)
                    candidate_metadata = FileMetadata(
                        size=post_info.st_size,
                        mtime_ns=post_info.st_mtime_ns,
                        ctime_ns=post_info.st_ctime_ns,
                    )
                    if pinned.keeps_open_across_replace:
                        if not _destination_state_unchanged(pinned, target, target_check, folder, log):
                            stop_cleanup = True
                        elif _unlink_verified_rollback(
                            pinned,
                            folder,
                            candidate,
                            file_id,
                            log,
                            "a damaged",
                            expected_metadata=candidate_metadata,
                        ):
                            changed = True
                    else:
                        unlink_after_close = (file_id, candidate_metadata, "a damaged")
                else:
                    post_info = pinned._verify_file_metadata(candidate, file_id, baseline, check_ctime=True)
                    candidate_mtime = post_info.st_mtime_ns
                    newer_by_mtime = candidate_mtime > target_mtime_ns
                    newer_by_sales = target_sales is not None and sales > target_sales
                    if newer_by_mtime or newer_by_sales:
                        log.warning(
                            "rollback copy %s is newer than verified destination; preserving it",
                            folder / candidate,
                        )
                        continue
                    candidate_metadata = FileMetadata(
                        size=post_info.st_size,
                        mtime_ns=post_info.st_mtime_ns,
                        ctime_ns=post_info.st_ctime_ns,
                    )
                    if pinned.keeps_open_across_replace:
                        if not _destination_state_unchanged(pinned, target, target_check, folder, log):
                            stop_cleanup = True
                        elif _unlink_verified_rollback(
                            pinned,
                            folder,
                            candidate,
                            file_id,
                            log,
                            "an obsolete",
                            expected_metadata=candidate_metadata,
                        ):
                            changed = True
                    else:
                        unlink_after_close = (file_id, candidate_metadata, "an obsolete")
        except FileNotFoundError:
            continue
        except (OSError, WrongKey, sqlcipher.Error) as error:
            log.warning(
                "rollback copy %s could not be verified (%s); preserving it",
                folder / candidate,
                error,
            )
            continue

        if stop_cleanup:
            break
        if unlink_after_close is not None:
            if not _destination_state_unchanged(pinned, target, target_check, folder, log):
                break
            verified_id, verified_metadata, label = unlink_after_close
            if _unlink_verified_rollback(
                pinned,
                folder,
                candidate,
                verified_id,
                log,
                label,
                expected_metadata=verified_metadata,
            ):
                changed = True
    if changed:
        pinned.sync()


def recover_rollbacks(folder: Path, name: str, key: bytes) -> None:
    """Recover verified `.rollback-*` copies and reconcile interrupted `.napos-rm-*` quarantines before disposable cleanup."""
    pattern = re.compile(
        rf"(?P<target>{name})(?:\.rollback-[0-9a-f]{{8}}(?:\.napos-rm-[0-9a-f]{{8}})?|\.napos-rm-[0-9a-f]{{8}})"
    )
    log = logging.getLogger(__name__)
    try:
        cm = pin_directory(folder)
        pinned = cm.__enter__()
    except OSError as error:
        log.warning("rollback copies could not be looked for: %s", error)
        return
    try:
        try:
            entries = pinned.listdir()
        except OSError as error:
            log.warning("rollback copies could not be looked for: %s", error)
            return
        grouped: dict[str, list[str]] = {}
        for entry in entries:
            matched = pattern.fullmatch(entry)
            if matched is not None:
                grouped.setdefault(matched.group("target"), []).append(entry)
        if not grouped:
            return
        for target, candidates in grouped.items():
            # Prefer the newest rollback entry if more than one exists for the same destination,
            # breaking ties in favor of non-quarantined rollback entries over interrupted quarantines.
            ranked: list[tuple[int, int, str]] = []
            for candidate in candidates:
                try:
                    info = pinned.lstat(candidate)
                except OSError:
                    continue
                priority = 0 if ".napos-rm-" in candidate else 1
                ranked.append((info.st_mtime_ns, priority, candidate))
            ranked.sort(reverse=True)
            timed: list[tuple[int, str]] = [(mtime_ns, candidate) for mtime_ns, _priority, candidate in ranked]
            if not timed:
                continue
            target_check = _verify_pinned_backup(pinned, target, key)
            if target_check.status is _BackupCheckStatus.VALID:
                try:
                    pinned.sync()
                except OSError as sync_error:
                    log.warning(
                        "verified destination %s could not be synced before rollback cleanup (%s); preserving rollback copies",
                        folder / target,
                        sync_error,
                    )
                    continue
                if not _destination_state_unchanged(pinned, target, target_check, folder, log):
                    continue
                _cleanup_obsolete_rollbacks(pinned, target, target_check, folder, key, timed, log)
                continue
            if target_check.status is _BackupCheckStatus.INCONCLUSIVE:
                log.warning(
                    "destination %s could not be verified (%s); preserving destination and rollback copies",
                    folder / target,
                    target_check.error,
                )
                continue
            # target_check.status is MISSING or CORRUPT: safe to restore a verified rollback copy.
            restored = False
            for index, (_candidate_mtime_ns, candidate) in enumerate(timed):
                try:
                    pinned.verify()
                    pinned.lstat(candidate)
                except FileNotFoundError:
                    continue
                except OSError as error:
                    log.warning(
                        "rollback copy %s could not be verified (%s); preserving it",
                        folder / candidate,
                        error,
                    )
                    continue

                deferred_restore: tuple[FileIdentity, FileMetadata, int] | None = None
                deferred_corrupt: tuple[FileIdentity, FileMetadata] | None = None
                stop_recovery = False
                restored_id: FileIdentity | None = None
                restored_metadata: FileMetadata | None = None
                restored_sales: int | None = None
                try:
                    with pinned.verified_readback(candidate) as (readback_path, file_id):
                        baseline = _readback_baseline(pinned, candidate, file_id)
                        try:
                            _, sales = check_copy(readback_path, key)
                        except RuntimeError:
                            post_info = pinned._verify_file_metadata(candidate, file_id, baseline, check_ctime=True)
                            candidate_metadata = FileMetadata(
                                size=post_info.st_size,
                                mtime_ns=post_info.st_mtime_ns,
                                ctime_ns=post_info.st_ctime_ns,
                            )
                            # Definitively damaged rollback copy (decrypted with key, failed integrity check);
                            # do not restore, and remove only if verified identity and metadata still match.
                            if pinned.keeps_open_across_replace:
                                if _unlink_verified_rollback(
                                    pinned,
                                    folder,
                                    candidate,
                                    file_id,
                                    log,
                                    "a damaged",
                                    expected_metadata=candidate_metadata,
                                ):
                                    pinned.sync()
                            else:
                                deferred_corrupt = (file_id, candidate_metadata)
                        else:
                            cand_info = pinned._verify_file_metadata(candidate, file_id, baseline, check_ctime=True)
                            cand_metadata = FileMetadata(
                                size=cand_info.st_size,
                                mtime_ns=cand_info.st_mtime_ns,
                                ctime_ns=cand_info.st_ctime_ns,
                            )
                            restored_id = file_id
                            restored_sales = sales
                            if pinned.keeps_open_across_replace:
                                restored_metadata = _publish_restored_rollback(
                                    pinned,
                                    candidate,
                                    target,
                                    file_id,
                                    target_check,
                                    folder,
                                    key,
                                    log,
                                    expected_metadata=cand_metadata,
                                )
                                if restored_metadata is None:
                                    stop_recovery = True
                                else:
                                    restored = True
                            else:
                                deferred_restore = (file_id, cand_metadata, sales)
                except FileNotFoundError:
                    continue
                except (OSError, WrongKey, sqlcipher.Error) as error:
                    log.warning(
                        "rollback copy %s could not be verified (%s); preserving it",
                        folder / candidate,
                        error,
                    )
                    continue

                if deferred_corrupt is not None:
                    corrupt_id, corrupt_metadata = deferred_corrupt
                    if _unlink_verified_rollback(
                        pinned,
                        folder,
                        candidate,
                        corrupt_id,
                        log,
                        "a damaged",
                        expected_metadata=corrupt_metadata,
                    ):
                        pinned.sync()
                    continue
                if deferred_restore is not None:
                    restored_id, cand_metadata, restored_sales = deferred_restore
                    restored_metadata = _publish_restored_rollback(
                        pinned,
                        candidate,
                        target,
                        restored_id,
                        target_check,
                        folder,
                        key,
                        log,
                        expected_metadata=cand_metadata,
                    )
                    if restored_metadata is None:
                        stop_recovery = True
                    else:
                        restored = True
                if stop_recovery:
                    break
                if restored and restored_metadata is not None:
                    restored_check = _BackupCheckResult(
                        _BackupCheckStatus.VALID,
                        file_id=restored_id,
                        mtime_ns=restored_metadata.mtime_ns,
                        size=restored_metadata.size,
                        ctime_ns=restored_metadata.ctime_ns,
                        sales=restored_sales,
                    )
                    _cleanup_obsolete_rollbacks(pinned, target, restored_check, folder, key, timed[index + 1 :], log)
                    break
            if restored:
                log.info("recovered previous verified backup for %s from rollback copy", folder / target)
    finally:
        cm.__exit__(None, None, None)


def clear_partials(folder: Path, name: str) -> None:
    """Remove half copies that a crash or a power cut left behind. `name` is a pattern for the finished one."""
    left = re.compile(rf"{name}\.partial-[0-9a-f]{{8}}(-journal|-wal|-shm)?")
    pinned = active_pinned_directory(folder)
    if pinned is not None:
        pinned.verify()
        try:
            names = [entry for entry in pinned.listdir() if left.fullmatch(entry)]
        except OSError as error:  # it only costs space; the backup itself says if the folder is no good
            logging.getLogger(__name__).warning("half copies could not be looked for: %s", error)
            return
        for entry in names:
            try:
                pinned.unlink(entry)
            except OSError as error:
                logging.getLogger(__name__).warning("a half copy could not be removed: %s", error)
        return
    try:
        found = [path for path in folder.iterdir() if left.fullmatch(path.name)]
    except OSError as error:  # it only costs space; the backup itself says if the folder is no good
        logging.getLogger(__name__).warning("half copies could not be looked for: %s", error)
        return
    for path in found:
        try:
            path.unlink()
        except OSError as error:
            logging.getLogger(__name__).warning("a half copy could not be removed: %s", error)


def check_copy(path: Path, key: bytes) -> tuple[int, int]:
    """Read every page of a finished copy, and return its schema version and how many sales it has.

    It must stand alone: no till has it open and it has no log. It is not migrated or changed.
    """
    check = open_encrypted(path, key, mode="ro")
    try:
        try:
            check.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except sqlcipher.OperationalError:
            raise
        except sqlcipher.DatabaseError as error:
            # A later schema page may be damaged even after the key opened page one.
            if getattr(error, "sqlite_errorcode", None) != sqlcipher.SQLITE_NOTADB:
                raise RuntimeError("the backup does not read back") from error
            raise WrongKey(f"{path} cannot be read with this key") from error
        if (
            check.execute("PRAGMA cipher_integrity_check").fetchall()
            or check.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
        ):
            raise RuntimeError("the backup does not read back")
        if check.execute("PRAGMA foreign_key_check").fetchall():
            raise RuntimeError("the backup has broken foreign keys")
        return check.execute("PRAGMA user_version").fetchone()[0], _sales_in(check)
    finally:
        check.close()


def is_full(error: BaseException) -> bool:
    """Whether a write failed for want of room on the destination, as the system or as the database says it."""
    if isinstance(error, LocalReadbackSpaceError):
        return False
    if isinstance(error, OSError):
        return error.errno == errno.ENOSPC
    return isinstance(error, sqlcipher.OperationalError) and "database or disk is full" in str(error)


def _check_readback_copy(readback_path: Path, key: bytes, label: Path) -> tuple[int, int]:
    """Run `check_copy` on a readback path, marking local temp-storage full errors as `LocalReadbackSpaceError`."""
    try:
        return check_copy(readback_path, key)
    except (OSError, sqlcipher.OperationalError) as error:
        if is_full(error):
            raise LocalReadbackSpaceError(
                errno.ENOSPC,
                f"no room in local temporary storage to verify {label}",
            ) from error
        raise


def _private_file(path: Path) -> None:
    """Private from the start, and not only once it is whole: what is written into it follows."""
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try_to_restrict(path)  # encrypted, and often on a USB stick


def _export(source: str, local: Path, key: bytes) -> tuple[int, int]:
    """Write one moment of the database at `source` into `local`. Returns its schema version and sales."""
    validate_key(key)
    _private_file(local)
    # mode=rw: a database that has been moved or unmounted is an error, not a new empty one,
    # and a closed WAL database without a -shm file needs write access to initialize -shm.
    reader = open_encrypted(source, key, mode="rw")
    try:
        reader.execute(f"ATTACH DATABASE ? AS copy KEY \"x'{key.hex()}'\"", (str(local),))
        reader.execute("BEGIN")
        try:
            version = reader.execute("PRAGMA user_version").fetchone()[0]
            sales = _sales_in(reader)
            reader.execute("SELECT sqlcipher_export('copy')").fetchone()
            reader.execute(f"PRAGMA copy.user_version = {version}")
            reader.execute("COMMIT")
        except BaseException:
            if reader.in_transaction:
                reader.execute("ROLLBACK")
            raise
        reader.execute("DETACH DATABASE copy")
    finally:
        reader.close()
    return version, sales


def _deliver(local: Path, destination: Path, key: bytes, expected: tuple[int, int]) -> None:
    """Copy the finished export to `destination`, read it back there, and only then give it that name.

    Transactional verified-to-published identity invariant:
    - Fails closed *before* publication if the platform lacks pinned-directory guarantees
      (POSIX `dir_fd` + `O_NOFOLLOW`, or Windows non-following handle pinning).
    - Exclusive creation (`O_CREAT | O_EXCL | O_NOFOLLOW` on POSIX `dir_fd`, `CREATE_NEW` without
      `FILE_SHARE_WRITE`/`FILE_SHARE_DELETE` on Windows) yields a non-zero `FileIdentity` (or fails
      closed if the filesystem cannot provide one).
    - On POSIX (`dir_fd`), `copy` stays open across readback (`verify_fd_digest`, which streams
      bytes directly from the open file descriptor and verifies its SHA-256 digest against the
      verified `local` export with zero additional local temporary copies) and transactional
      publication (`publish_verified`), preventing inode reuse while verifying the published entry
      matches the exact verified inode.
    - On Windows, `copy` is flushed, fsynced, and closed first so any writer-close LastWriteTime
      finalization completes, then reopened read-only via `verified_readback` (`FILE_SHARE_READ`
      only) for `check_copy` and metadata capture immediately before `publish_verified`.
    - `publish_verified` preserves any pre-existing verified regular file at `destination` before
      replacing; if post-replace identity verification fails while `destination` still belongs to
      this publication, it restores the previous good backup (or removes the damaged owned entry
      when none existed) before raising, while preserving any destination whose identity no longer
      belongs to this publication.
    """
    # Written beside the destination and renamed, so a half copy never takes its name.
    partial_name = f"{destination.name}.partial-{secrets.token_hex(4)}"
    with pin_directory(destination.parent) as pinned:
        if not pinned.supports_transactional_publish:
            raise OSError(f"cannot publish backup transactionally in {destination.parent}")
        created = False
        try:
            handle, partial_id = pinned.open_new_file(partial_name)
            created = True
            try:
                copy = os.fdopen(handle, "r+b")
            except BaseException:
                os.close(handle)
                raise
            with copy:
                hashing_writer = _HashingWriter(copy)
                with local.open("rb") as incoming:
                    local_pre = os.fstat(incoming.fileno())
                    shutil.copyfileobj(incoming, hashing_writer)
                local_bytes = hashing_writer.bytes_written
                local_digest = hashing_writer.digest.digest()
                copy.flush()
                os.fsync(copy.fileno())
                if pinned.keeps_open_across_replace:
                    pre_info = pinned.lstat(partial_name)
                    baseline = pinned.verify_fd_digest(
                        copy.fileno(),
                        partial_name,
                        partial_id,
                        expected_digest=local_digest,
                        expected_size=local_bytes,
                    )
                    if (baseline.size, baseline.mtime_ns, baseline.ctime_ns) != _stat_signature(pre_info):
                        raise OSError(f"{destination.parent / partial_name} changed during verification")
                    if _check_readback_copy(local, key, destination.parent / partial_name) != expected:
                        raise RuntimeError("the backup does not read back")
                    local_post = os.lstat(local)
                    if (
                        local_post.st_dev,
                        local_post.st_ino,
                        local_post.st_size,
                        local_post.st_mtime_ns,
                        local_post.st_ctime_ns,
                    ) != (
                        local_pre.st_dev,
                        local_pre.st_ino,
                        local_pre.st_size,
                        local_pre.st_mtime_ns,
                        local_pre.st_ctime_ns,
                    ):
                        raise OSError(f"{local} changed during verification")
                    post_info = pinned._verify_file_metadata(partial_name, partial_id, baseline, check_ctime=True)
                    partial_metadata = FileMetadata(
                        size=post_info.st_size,
                        mtime_ns=post_info.st_mtime_ns,
                        ctime_ns=post_info.st_ctime_ns,
                    )
                    created = False
                    pinned.publish_verified(
                        partial_name,
                        destination.name,
                        partial_id,
                        expected_metadata=partial_metadata,
                    )
            if not pinned.keeps_open_across_replace:
                # On Windows, closing the writer handle may finalize LastWriteTime on NTFS/FAT/SMB.
                # Reopen read-only (FILE_SHARE_READ only) to verify contents and capture post-close
                # metadata; closing the read-only handle does not modify LastWriteTime.
                with pinned.verified_readback(partial_name) as (readback_path, readback_id):
                    if readback_id != partial_id:
                        raise FileIdentityMismatchError(f"{destination.parent / partial_name} changed while writing")
                    baseline = _readback_baseline(pinned, partial_name, partial_id)
                    if _check_readback_copy(readback_path, key, destination.parent / partial_name) != expected:
                        raise RuntimeError("the backup does not read back")
                    post_info = pinned._verify_file_metadata(partial_name, partial_id, baseline, check_ctime=True)
                    partial_metadata = FileMetadata(
                        size=post_info.st_size,
                        mtime_ns=post_info.st_mtime_ns,
                        ctime_ns=post_info.st_ctime_ns,
                    )
                created = False
                pinned.publish_verified(
                    partial_name,
                    destination.name,
                    partial_id,
                    expected_metadata=partial_metadata,
                )
        finally:
            if created:
                pinned.unlink(partial_name, missing_ok=True, verify=False)


def _rollback_space_needed(destination: Path) -> int:
    """Extra bytes needed to stage a rollback copy of `destination` when hard links are unavailable."""
    try:
        with pin_directory(destination.parent) as pinned:
            return pinned.rollback_extra_bytes(destination.name)
    except OSError:
        return 0


def backup(
    connection: Connection | Path,
    destination: Path,
    key: bytes,
    replace: bool = False,
    make_room: Callable[[int], bool] | None = None,
) -> None:
    """Write a consistent, encrypted copy and check that it reads back.

    The copy is made on a connection of its own, so a failure cannot leave the
    till's connection with a half-written database attached to it. A path is what
    the automatic copies pass while the till runs, and what the runbook's manual
    command passes for a closed one. The source is never created or migrated. A
    closed till is held until the export has been read, so one started meanwhile
    is refused.

    The database is exported to a file beside itself and that file is then copied,
    so a destination that stops answering never holds a read of the database, which
    would keep its log from being trimmed. `make_room` is told the size of the copy
    when the destination is full, and says whether to try again.
    """
    if destination.exists() and not replace:
        raise FileExistsError(destination)
    checked: AbstractContextManager[None] = nullcontext()
    if isinstance(connection, Path):
        if connection.exists() and connection.stat().st_size == 0:
            raise FileNotFoundError(f"{connection} is empty. Restore the database from a backup.")
        checked = _check_log_of_closed_till(connection, key)
        source = str(connection)
    else:
        source = next(row[2] for row in connection.execute("PRAGMA database_list").fetchall() if row[1] == "main")
    # Beside the database, as before an upgrade, the export is the copy: a second one would only need the room.
    beside = destination.parent.resolve() == Path(source).parent.resolve()
    exported = destination.name if beside else f"{Path(source).name}.export"
    local = Path(source).with_name(f"{exported}.partial-{secrets.token_hex(4)}")
    try:
        try:
            with checked:  # a closed till stays held until the reader is closed
                if beside:
                    recover_rollbacks(destination.parent, re.escape(destination.name), key)
                    if destination.exists() and not replace:
                        raise FileExistsError(destination)
                    clear_partials(destination.parent, re.escape(destination.name))
                version, sales = _export(source, local, key)
            made = check_copy(local, key)
        except (OSError, sqlcipher.OperationalError) as error:
            if not is_full(error):
                raise
            # Not the destination's fault: nothing there should be given up for it.
            raise RuntimeError(f"no copy was made: there is no room for one beside {source}") from error
        if made[0] != version or made[1] < sales:
            raise RuntimeError("the backup is missing data")
        if beside:
            with local.open("r+b") as file:
                os.fsync(file.fileno())
            local.replace(destination)
            sync_folder(destination.parent)
            return
        recover_rollbacks(destination.parent, re.escape(destination.name), key)
        if destination.exists() and not replace:
            raise FileExistsError(destination)
        clear_partials(destination.parent, re.escape(destination.name))
        export_size = local.stat().st_size
        while True:
            try:
                _deliver(local, destination, key, made)
                return
            except (OSError, sqlcipher.OperationalError) as error:
                if not is_full(error) or make_room is None:
                    raise
                needed = export_size + _rollback_space_needed(destination)
                if not make_room(needed):
                    raise
    finally:
        local.unlink(missing_ok=True)

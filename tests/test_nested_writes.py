"""Repository writes must remain atomic when composed."""

import pytest

from napos.data.database import open_encrypted, transaction


def test_nested_writes_rollback_at_the_right_boundary() -> None:
    db = open_encrypted(":memory:", bytes(32))
    try:
        assert db.execute("PRAGMA trusted_schema").fetchone() == (0,)
        db.execute("CREATE TABLE sample (value INTEGER)")
        with transaction(db):
            db.execute("INSERT INTO sample VALUES (1)")
            with pytest.raises(ValueError), transaction(db):
                with transaction(db):
                    db.execute("INSERT INTO sample VALUES (2)")
                raise ValueError
            db.execute("INSERT INTO sample VALUES (3)")
        with pytest.raises(ValueError), transaction(db):
            with transaction(db):
                db.execute("INSERT INTO sample VALUES (4)")
            raise ValueError
        assert db.execute("SELECT value FROM sample ORDER BY value").fetchall() == [(1,), (3,)]
    finally:
        db.close()


def test_snapshot_refuses_writes_and_restores_connection_mode() -> None:
    from sqlcipher3 import dbapi2 as sqlcipher

    from napos.data.stored_value import StoredValueStore

    db = open_encrypted(":memory:", bytes(32))
    try:
        db.execute("CREATE TABLE sample (value INTEGER)")
        store = StoredValueStore(db)
        with store.read_snapshot(), store.read_snapshot(), pytest.raises(sqlcipher.OperationalError), transaction(db):
            db.execute("INSERT INTO sample VALUES (1)")
        db.execute("INSERT INTO sample VALUES (2)")
        assert db.execute("SELECT * FROM sample").fetchall() == [(2,)]
        db.execute("PRAGMA query_only = ON")
        with store.read_snapshot():
            assert db.in_transaction
        assert db.execute("PRAGMA query_only").fetchone() == (1,)
    finally:
        db.close()

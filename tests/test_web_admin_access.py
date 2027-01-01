"""LAN binding and per-administrator client certificates for web admin (#251)."""

import hashlib
import json

import pytest

from napos import demo
from napos.domain.access import Person
from napos.ui.controller import demo_till
from napos.web.catalogue import Catalogue
from napos.web.server import Access, parse_access

FINGERPRINT = "ab" * 32


def test_access_defaults_are_loopback_single_administrator() -> None:
    assert parse_access({}) == Access(bind="127.0.0.1", host="localhost", administrators=None)


def test_access_lan_bind_host_and_administrators() -> None:
    colon_fingerprint = ":".join(FINGERPRINT[i : i + 2] for i in range(0, 64, 2)).upper()
    access = parse_access(
        {
            "bind": "192.168.1.50",
            "host": "Till.Local",
            "administrators": [
                {"name": "Matt", "sha256": colon_fingerprint},
                {"name": "Matt", "sha256": "cd" * 32},
                {"name": "Bill", "sha256": "ef" * 32},
            ],
        }
    )
    assert access.bind == "192.168.1.50"
    assert access.host == "till.local"
    assert access.administrators == {FINGERPRINT: "Matt", "cd" * 32: "Matt", "ef" * 32: "Bill"}


@pytest.mark.parametrize(
    "bind",
    [
        "0.0.0.0",
        "8.8.8.8",
        "169.254.1.1",
        "224.0.0.1",
        "till.local",
        "::1",
        "192.168.1.999",
        8443,
        # ipaddress.is_private covers these; they are not LAN addresses.
        "240.0.0.1",
        "0.1.2.3",
        "192.0.0.170",
        "192.0.2.1",
        "198.51.100.1",
        "203.0.113.1",
        "100.64.0.1",
        "172.32.0.1",
    ],
)
def test_access_refuses_unsafe_bind(bind: object) -> None:
    with pytest.raises(ValueError, match="bind"):
        parse_access({"bind": bind, "administrators": [{"name": "Matt", "sha256": FINGERPRINT}]})


@pytest.mark.parametrize("bind", ["192.168.1.50", "10.0.0.5", "172.16.0.5"])
def test_access_lan_bind_requires_per_administrator_list(bind: str) -> None:
    # No legacy fallback beyond loopback: a LAN bind without the explicit
    # certificate list is refused, even though administrator.txt may exist.
    with pytest.raises(ValueError, match="requires administrators"):
        parse_access({"bind": bind, "host": "till.local"})
    access = parse_access(
        {"bind": bind, "host": "till.local", "administrators": [{"name": "Matt", "sha256": FINGERPRINT}]}
    )
    assert access.administrators == {FINGERPRINT: "Matt"}


def test_access_loopback_bind_may_keep_single_administrator() -> None:
    assert parse_access({"bind": "127.0.0.1", "host": "till.local"}).administrators is None


@pytest.mark.parametrize("host", ["till.local:8443", "https://till.local", "-till.local", "till..local", "", 42])
def test_access_refuses_bad_host(host: object) -> None:
    with pytest.raises(ValueError, match="host"):
        parse_access({"host": host})


@pytest.mark.parametrize(
    "raw",
    [
        {"administrators": []},
        {"administrators": [{"name": "Matt"}]},
        {"administrators": [{"name": "Matt", "sha256": "xyz"}]},
        {"administrators": [{"name": " ", "sha256": FINGERPRINT}]},
        {
            "administrators": [
                {"name": "Matt", "sha256": FINGERPRINT},
                {"name": "Bill", "sha256": FINGERPRINT},
            ]
        },
        {"bind": "127.0.0.1", "surprise": True},
    ],
)
def test_access_refuses_bad_administrators_and_unknown_fields(raw: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        parse_access(raw)


def test_batch_is_attributed_to_and_only_approved_by_its_administrator() -> None:
    till = demo_till()
    try:
        till.people["Second"] = Person("Second", admin=True)
        editor = Catalogue(till, demo.ADMIN)
        view = editor.snapshot("Second")
        bread = next(row for row in view["products"] if row["key"] == "bread")
        review = editor.review(
            {
                "shop": view["shop"],
                "footer": view["footer"],
                "previous": [view["shop"], view["footer"], view["currency"]["code"]],
                "products": [dict(bread, cents=787)],
            },
            "Second",
        )
        with pytest.raises(ValueError, match="Review this batch again"):
            editor.approve(review["token"], demo.ADMIN)
        editor.approve(review["token"], "Second")
        assert till.products["bread"].price == 787
        actors = [row[0] for row in till.store.db.execute("SELECT actor FROM catalog_audit")]
        assert actors == ["Second"]
        with pytest.raises(ValueError, match="unavailable"):
            editor.snapshot("Not An Admin")
    finally:
        till.close()


def test_settings_only_batch_is_audited_with_its_administrator() -> None:
    till = demo_till()
    try:
        till.people["Second"] = Person("Second", admin=True)
        editor = Catalogue(till, demo.ADMIN)
        view = editor.snapshot("Second")
        review = editor.review(
            {
                "shop": "Renamed Shop",
                "footer": view["footer"],
                "previous": [view["shop"], view["footer"], view["currency"]["code"]],
                "products": [],
            },
            "Second",
        )
        editor.approve(review["token"], "Second")
        assert till.store.shop_profile().name == "Renamed Shop"
        rows = till.store.db.execute(
            "SELECT actor, product_key, kind, decision, before, after FROM catalog_audit"
        ).fetchall()
        assert len(rows) == 1
        actor, product_key, kind, decision, before, after = rows[0]
        assert (actor, product_key, kind, decision) == ("Second", "", "shop profile", "approved")
        assert json.loads(before)["name"] == view["shop"]
        assert json.loads(after)["name"] == "Renamed Shop"
    finally:
        till.close()


def _write_certs(folder):
    """A dedicated CA, a localhost server certificate, and two client certificates."""
    import datetime
    import ipaddress

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.datetime.now(datetime.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Access Test CA")])
    ca_ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
        .add_extension(ca_ski, critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    leaf_usage = x509.KeyUsage(True, False, False, False, False, False, False, False, False)

    def leaf(common_name: str, usage: ExtendedKeyUsageOID, san: bool = False):
        key = ec.generate_private_key(ec.SECP256R1())
        builder = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)]))
            .issuer_name(ca_name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(leaf_usage, critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ca_ski), critical=False)
            .add_extension(x509.ExtendedKeyUsage([usage]), critical=False)
        )
        if san:
            builder = builder.add_extension(
                x509.SubjectAlternativeName(
                    [x509.DNSName("till.local"), x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]
                ),
                critical=False,
            )
        return builder.sign(ca_key, hashes.SHA256()), key

    def write_pair(name: str, cert, key) -> None:
        (folder / f"{name}.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        (folder / f"{name}.key").write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            )
        )

    (folder / "admin-ca.pem").write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    server_cert, server_key = leaf("till.local", ExtendedKeyUsageOID.SERVER_AUTH, san=True)
    write_pair("server", server_cert, server_key)
    clients = {}
    for name in ("listed", "unlisted"):
        cert, key = leaf(name, ExtendedKeyUsageOID.CLIENT_AUTH)
        write_pair(name, cert, key)
        clients[name] = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
    return clients


def test_access_replaced_during_startup_read_is_not_stamped_as_old(app, tmp_path, monkeypatch) -> None:
    """Atomic replacement mid-read must not bind old contents to the new file."""
    from pathlib import Path

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    pytest.importorskip("cryptography")
    from test_web_admin import _FakePortalHost

    from napos.web.server import Portal

    fingerprints = _write_certs(tmp_path)
    listed = {
        "bind": "127.0.0.1",
        "host": "till.local",
        "administrators": [{"name": demo.ADMIN, "sha256": fingerprints["listed"]}],
    }
    revoked = {
        "bind": "127.0.0.1",
        "host": "till.local",
        "administrators": [{"name": demo.ADMIN, "sha256": "00" * 32}],
    }
    access_path = tmp_path / "access.json"
    access_path.write_text(json.dumps(listed), encoding="utf-8")

    real_read_text = Path.read_text
    replaced = False

    def read_then_replace(self, *args, **kwargs):
        nonlocal replaced
        text = real_read_text(self, *args, **kwargs)
        if self.name == "access.json" and not replaced:
            replaced = True
            replacement = tmp_path / "access.json.new"
            replacement.write_text(json.dumps(revoked, indent=2), encoding="utf-8")
            replacement.replace(access_path)
        return text

    monkeypatch.setattr(Path, "read_text", read_then_replace)
    till = demo_till()
    portal = Portal(_FakePortalHost(till))
    try:
        portal.start(tmp_path, port=0)
        assert replaced
        current = portal._current_access()
        assert current is not None
        assert current.administrators == {"00" * 32: demo.ADMIN}
    finally:
        portal.stop()
        till.close()


def test_portal_per_administrator_certificates_and_live_revocation(app, tmp_path) -> None:
    import http.client
    import ssl
    import threading
    import time

    pytest.importorskip("uvicorn")
    pytest.importorskip("starlette")
    pytest.importorskip("cryptography")
    from test_web_admin import _FakePortalHost

    from napos.web.server import Portal

    fingerprints = _write_certs(tmp_path)
    access = {
        "bind": "127.0.0.1",
        "host": "till.local",
        "administrators": [{"name": demo.ADMIN, "sha256": fingerprints["listed"]}],
    }
    (tmp_path / "access.json").write_text(json.dumps(access), encoding="utf-8")

    till = demo_till()
    portal = Portal(_FakePortalHost(till))  # no administrator.txt name: access.json governs
    try:
        portal.start(tmp_path, port=0)
        bound_port = portal.port
        deadline = time.monotonic() + 5.0
        while (portal.server is None or not portal.server.started) and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert portal.server is not None and portal.server.started

        def get(client: str) -> int:
            context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=str(tmp_path / "admin-ca.pem"))
            context.load_cert_chain(certfile=str(tmp_path / f"{client}.pem"), keyfile=str(tmp_path / f"{client}.key"))
            box: list[int] = []
            err: list[BaseException] = []
            done = threading.Event()

            def call() -> None:
                try:
                    conn = http.client.HTTPSConnection("127.0.0.1", bound_port, context=context, timeout=5.0)
                    try:
                        conn.request(
                            "POST",
                            "/catalogue",
                            body=b"{}",
                            headers={
                                "Host": f"till.local:{bound_port}",
                                "Origin": f"https://till.local:{bound_port}",
                                "Content-Type": "application/json",
                            },
                        )
                        response = conn.getresponse()
                        response.read()
                        box.append(response.status)
                    finally:
                        conn.close()
                except BaseException as exc:  # noqa: BLE001
                    err.append(exc)
                finally:
                    done.set()

            thread = threading.Thread(target=call, daemon=True)
            thread.start()
            wait_deadline = time.monotonic() + 5.0
            while not done.is_set() and time.monotonic() < wait_deadline:
                app.processEvents()
                done.wait(0.005)
            thread.join(timeout=2.0)
            if err:
                raise err[0]
            assert done.is_set()
            return box[0]

        # The listed certificate acts as the named administrator; another
        # certificate from the same CA, not listed, is refused.
        assert get("listed") == 200
        assert get("unlisted") == 403

        # Removing the certificate revokes it on the next request.
        revoked = dict(access, administrators=[{"name": demo.ADMIN, "sha256": "00" * 32}])
        (tmp_path / "access.json").write_text(json.dumps(revoked), encoding="utf-8")
        assert get("listed") == 403

        # Deleting access.json fails closed instead of widening access.
        (tmp_path / "access.json").unlink()
        assert get("listed") == 403

        # Dropping the administrators list also fails closed.
        (tmp_path / "access.json").write_text(json.dumps({"bind": "127.0.0.1", "host": "till.local"}), encoding="utf-8")
        assert get("listed") == 403

        # Restoring the listing restores access without a restart.
        (tmp_path / "access.json").write_text(json.dumps(access), encoding="utf-8")
        assert get("listed") == 200
    finally:
        portal.stop()
        till.close()

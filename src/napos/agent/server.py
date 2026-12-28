"""Serve the isolated agent connector over standard input and output."""

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from .exchange import ACCESS, CATALOG, REQUEST, RESULTS, CachedSummaries, Exchange
from .protocol import Kind, Proposal, mapping, token


class Connector:
    def __init__(self, folder: Path) -> None:
        self.exchange = Exchange(folder)
        self._summary_cache: CachedSummaries = {}

    def _access(self) -> tuple[str, dict[str, object]]:
        try:
            access = mapping(self.exchange.read(ACCESS))
        except FileNotFoundError:
            raise ValueError("Agent access is off.") from None
        return token(access.get("epoch")), mapping(access.get("revisions"))

    @contextmanager
    def _session(self, *, inbox: bool = True) -> Iterator[None]:
        if not self.exchange.active():
            raise ValueError("Agent access is off.")
        with self.exchange.locked(inbox=inbox):
            yield

    def get_request(self) -> dict[str, object]:
        with self._session(inbox=False):
            self._access()
            try:
                return mapping(self.exchange.read(REQUEST))
            except FileNotFoundError:
                return {}

    def list_products(self, missing_picture_only: bool) -> list[dict[str, object]]:
        with self._session(inbox=False):
            self._access()
            products = self.exchange.read(CATALOG)
            if not isinstance(products, list):
                raise TypeError("Catalogue is unavailable.")
            rows = [mapping(entry) for entry in products]
            return [p for p in rows if not missing_picture_only or not p["has_picture"]]

    def propose(
        self, kind: Kind, key: str, note: str, fields: dict[str, object], *, request_id: str = ""
    ) -> dict[str, str]:
        with self._session():
            epoch, revisions = self._access()
            revision = ""
            if kind != "product":
                if key not in revisions:
                    raise ValueError("Unknown product.")
                revision = token(revisions[key])
            if kind == "picture":
                try:
                    request = mapping(self.exchange.read(REQUEST))
                except FileNotFoundError:
                    raise ValueError("There is no open picture request.") from None
                keys = request.get("product_keys")
                if not isinstance(keys, list) or key not in keys:
                    raise ValueError("This product is outside the open picture request.")
                if token(request.get("id")) != token(request_id):
                    raise ValueError(
                        "The picture request changed. Read the open request before generating more pictures."
                    )
            proposal = Proposal.create(epoch, kind, key, revision, request_id, note, fields)
            path, stamp = self.exchange.submit(proposal)
            self._summary_cache[path] = stamp, proposal.to_summary()
            return {**proposal.summary(), "status": "pending"}

    def list_proposals(self) -> list[dict[str, object]]:
        with self._session():
            epoch, _ = self._access()
            results = self.exchange.read(RESULTS)
            if not isinstance(results, list):
                raise TypeError("Decisions are unavailable.")
            decided = [mapping(value) for value in results]
            ids = {entry["id"] for entry in decided}
            pending: list[dict[str, object]] = [
                {**proposal.summary(), "status": "pending"}
                for proposal in self.exchange.pending_summaries(epoch, cache=self._summary_cache).values()
                if proposal.id not in ids
            ]
            return pending + decided


def main() -> None:
    parser = argparse.ArgumentParser(prog="napos-mcp", description="Not Another POS catalogue proposal connector")
    parser.add_argument("--dir", type=Path, required=True, metavar="EXCHANGE_DIR")
    args = parser.parse_args()

    try:
        from .sdk import serve
    except ImportError:
        parser.exit(1, "Install not-another-pos[agent] to use napos-mcp.\n")
    serve(Connector(args.dir))

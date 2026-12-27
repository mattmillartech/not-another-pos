# Not Another POS

A free and open-source point of sale for small shops and market stalls.

- Runs as a native desktop application on a touch screen. It is not a web app.
- Works with no network connection.
- Sells by item or by weight, with sizes, typed or stepped quantities and fractions.
- Tracks each way of paying separately, including payment methods you define yourself.
- Barcodes are supported and optional.

## Status

Early, and not ready for real selling yet. The screens can be tried with made-up products, and a trial mode saves sales in an encrypted database. See [the design](docs/design.md), [the screens](docs/UI.md) and [the runbook](docs/RUNBOOK.md).

## Try the screens

With [uv](https://docs.astral.sh/uv/) installed:

    uv run napos --demo          # nothing is saved
    uv run napos --trial DIR     # sales are saved, encrypted, in DIR

Both use made-up products. The demo's admin passcode is 1234; a new trial asks you to choose one. Refunds are under Admin, then Sales. In a trial the day-close screen is off. The pictures in [docs/screens](docs/screens) are of it.

## Licence

GPL-3.0-or-later. See [LICENSE](LICENSE).

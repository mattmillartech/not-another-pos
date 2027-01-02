# Agent connector

The connector lets an MCP client read the product catalogue and submit proposals to a
till administrator. Access starts off each time the till opens. In trial mode, an
administrator can turn it on under **Admin → Review changes** (the tile appears on
Admin home only in trial mode and reviews both MCP agent proposals and changes
submitted for till review from the web admin). Pending change counts appear on the
**Admin (N)** header button on Start and Sell and on the **Review changes** tile on
Admin home (**N to review** or **Nothing waiting**).

**Ask for pictures** opens a request for the visible products that have no picture.
A new request replaces the previous one. The agent uses its own image tool and submits
the result. The till makes no requests to an AI service. Review the current and proposed
picture side by side, or view the old and new values for a product change. Approve or
reject with an administrator passcode. **Review picture batch** shows the proposed pictures
six to a page, and its **Approve N pictures** button (**Approve 1 picture** for one picture)
applies the batch after the passcode. **Cancel request**
closes an open request. A batch approval applies only the picture
proposals present when you tap the button. Product changes and new products are reviewed
individually. The till skips stale or invalid proposals and explains what happened.

## What the agent can access

The catalogue contains the product key, name, category, unit, weighed flag, price in whole
cents, hidden flag, whether it has a picture, barcode and short code. The picture request
contains an ID and the requested product keys. Proposal status includes the ID, kind,
product key and pending, approved or rejected status. The connector can see up to 100
decisions from the current access session. It cannot read the administrator's identity
or audit details.

A product's supplier is not in the catalogue the connector reads, and a proposal cannot set it.
Approving a change or a picture leaves the supplier as it was. A new product starts with none.

The catalogue also says each product's pack (`pack_name`, `pack_size` and `pack_price_cents`, empty and 0 for
none) and whether it is sold in decimal amounts (`decimals`). A proposal cannot set these, and approving one
leaves them as they were. A changed price is the price of one piece; the pack price stays.

The exchange contains no sales, payments, payouts, payees, rates, cashier records,
passcodes, discounts, vouchers, stock counts, current product picture bytes, or database
keys. Catalogue text is shared as entered by the store. Keep personal information out of
product names, categories, barcodes and short codes.

| MCP tool | Purpose |
| --- | --- |
| `get_request` | Read the active picture request, or an empty object when none is open. |
| `list_products` | Read the catalogue. Set `missing_picture_only` to true for products without pictures. |
| `propose_picture` | Send `product_key`, the `request_id` from `get_request`, `image_base64` and an optional `note`. The key must be in that still-open request. |
| `propose_change` | Send `product_key` and any of `name`, `price_cents`, `category` and `hidden`, plus an optional `note`. |
| `propose_product` | Send `name`, `price_cents`, `category`, optionally `weighed`, `unit` and `note`. Use the till's configured weighing unit for weighed products. |
| `list_proposals` | Read pending and recently decided proposal statuses. |

Up to 16 proposals may be pending. Pictures can be JPEG, PNG or WebP, up to 2 MiB before
base64 encoding. Send plain base64 without a data URL prefix. The app decodes, scales to a
maximum of 320 pixels on the longest edge and re-encodes to JPEG without source metadata
before displaying or saving a proposal. Turning access off deletes the catalogue, the
request and pending proposals. Approved changes and the private audit remain in the till.

## Run locally

From the root of a source checkout, install the optional SDK extra with uv.

```sh
uv sync --locked --extra agent
```

To run the connector directly from the checkout, use:

```sh
uv run --locked --extra agent napos-mcp --dir /path/to/exchange
```

The till can run without this extra. The default exchange is the `agent` subfolder of the
till's data directory. To choose a dedicated directory, start the till with
`napos --trial /path/to/data --agent-dir /path/to/exchange`.

In an MCP client that takes an `mcpServers` configuration, point `command` to the absolute
path of the connector executable in the checkout's virtual environment (`.venv/bin/napos-mcp`
on Linux or `.venv\Scripts\napos-mcp.exe` on Windows) and use the same absolute exchange path
as the till. On Windows, escape backslashes in JSON. Use a local filesystem that supports
file locking and atomic replacements, such as NTFS on Windows.

```json
{
  "mcpServers": {
    "napos": {
      "command": "/path/to/checkout/.venv/bin/napos-mcp",
      "args": ["--dir", "/path/to/exchange"]
    }
  }
}
```

## Connect over SSH

An agent with a full shell as the till's OS user can read the database key file. Give a
remote agent only a restricted SSH forced command. For defense in depth, run it as a
separate account with access to the exchange only. Keep its executable, environment,
parent directories and SSH configuration under administrative control.

Use a dedicated exchange directory outside the data directory and keep its root owned by
the till user. Links above the exchange directory are followed once, when the till and the
connector start. The directory itself and everything in it must not be links. For example,
on Linux use a dedicated group containing the till and connector users, a setgid root
directory with mode `2750` and a precreated setgid `inbox` subdirectory with mode `2770`.
The group can read the export, read and write the lock file and write the inbox. Keep the
exchange root and its ancestors unwritable by the connector. On Windows grant equivalent
ACLs. Use one dedicated exchange per till. An unclean exit may leave exchange files on
disk until the till next starts. Access revocation cannot remove copies already made by a
client.

On the SSH host, give the connector key an entry in the target account's
`authorized_keys` with `restrict` and a fixed command. Replace the executable, exchange
path and key with your own values. The fixed command must ignore `SSH_ORIGINAL_COMMAND`
and write only MCP messages to stdout. See the [OpenSSH authorized_keys manual](https://man.openbsd.org/sshd.8#AUTHORIZED_KEYS_FILE_FORMAT).

```text
restrict,command="/path/to/bin/napos-mcp --dir /path/to/exchange" ssh-ed25519 <public-key>
```

Configure the client to launch SSH without a TTY. Use a dedicated key and verify the
remote host key using your normal SSH configuration.

```json
{
  "mcpServers": {
    "napos": {
      "command": "ssh",
      "args": ["-T", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes", "-i", "/path/to/key", "connector@example.invalid"]
    }
  }
}
```

The connector uses only stdio. SSH carries that stream to the client without opening a
new MCP listener.

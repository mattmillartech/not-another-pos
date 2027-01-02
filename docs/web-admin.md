# Web administration

This experimental editor is off by default. It edits product names, prices, shop name and receipt footer. Hidden products are excluded and pack prices stay unchanged. An administrator can filter products, inspect edited rows and review up to 16 edited products together. The editor never requests the till's database key or passcodes.

Use a dedicated administrator certificate authority. Never use a public or general-purpose CA. Keep the CA signing key offline, store client private keys only on the administrator's device and keep the configuration outside the repository. Limit configuration and key access to the till account.

By default the editor is reachable only on the till itself, and every client certificate issued by the dedicated authority has the rights of the single active administrator named in the configuration. An optional `access.json` in the configuration folder can instead bind a private LAN address and list each client certificate by fingerprint against the administrator it acts as. Then access is attributed per person in the audit record, a certificate that is not listed is refused even though the CA issued it, and removing a certificate from the list revokes it on the next request without restarting the till or replacing the CA.

1. Install the web extra with `uv sync --locked --extra web`.
2. Start `uv run --locked --extra web napos --trial DIR` without the editor, finish first-start setup on the till (catalogue and editing requests fail until setup is complete), check the exact active administrator names (a new trial uses the case-sensitive default `Admin`) and quit.
3. Provide a TLS certificate in `server.pem`, its private key in `server.key`, and the dedicated client CA certificate in `admin-ca.pem` in a private configuration folder. Import each administrator's client certificate and key in that administrator's browser. The browser must trust the server certificate, and the certificate must cover the hostname or address used to reach the editor.
4. For use on the till itself, put the active administrator name in `administrator.txt`, provide a TLS certificate for localhost, start `uv run --locked --extra web napos --trial DIR --web-admin CONFIG`, and open `https://localhost:8443` (not `https://127.0.0.1:8443`) on the same machine. The listener binds only to IPv4 loopback, and any other `Host` header returns HTTP 403. Do not expose it via a proxy. If startup fails, errors are logged to `DIR/logs/napos.log` (or the fallback log directory under [Logs and kiosk restarts](RUNBOOK.md#logs-and-kiosk-restarts)) while the till continues to open with no on-screen dialog.
5. For use from other devices on a trusted LAN, add `access.json` to the configuration folder instead:

   ```json
   {
     "bind": "192.168.1.50",
     "host": "till.local",
     "administrators": [
       {"name": "Matt", "sha256": "AA:BB:CC:..."},
       {"name": "Bill", "sha256": "DD:EE:FF:..."}
     ]
   }
   ```

   `bind` is the till's own private LAN IPv4 address (RFC 1918). Public and reserved addresses, `0.0.0.0` and hostnames are refused at startup, so the editor cannot be exposed to the internet by configuration. A bind beyond loopback requires the `administrators` list: there is no single-administrator fallback on the LAN. `host` is the hostname or address administrators type, exactly as in `https://till.local:8443`; the server certificate must cover it, and any other `Host` returns HTTP 403. Each `sha256` is that client certificate's SHA-256 fingerprint, for example from `openssl x509 -in client.pem -noout -fingerprint -sha256`; colons and case do not matter. Each `name` must be an exact active administrator name on the till. One administrator may list several certificates, one per device. With `administrators` present, `administrator.txt` is not used. Changing `bind` or `host` takes effect on restart; changing `administrators` takes effect on the next request. If `access.json` is deleted or stops parsing after startup, every request is refused until it is restored, rather than widening access. Keep the LAN trusted, allow port 8443 through the till's firewall only from that LAN, and never forward the port from the internet or expose it via a proxy.
6. Review the exact changes. You can either:
   - **Approve & apply** immediately: at the till, finish any checkout and return to Sign in, then approve the batch within two minutes as the same administrator who reviewed it.
   - **Submit for till review**: queue the reviewed changes into the till's unified **Admin → Review changes** queue (`POST /approve` with `mode: "queue"`), even while the till is busy selling or MCP agent access is off. An administrator approves or rejects each pending change with their passcode on the till, where it is attributed to **Web admin** and recorded in the catalogue audit trail.
   A new review replaces the previous one. Reload after a conflict or timeout to check what was saved.

To disable access, restart without the flag. To revoke one client certificate in the per-administrator arrangement, remove its entry from `access.json`. In the default single-administrator arrangement, browser certificates are not individually attributed or revoked by the application: disable the listener and replace the dedicated CA and client certificates before restarting.

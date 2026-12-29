# Local web administration

This experimental editor is off by default. It edits product names, prices, shop name and receipt footer. Hidden products are excluded and pack prices stay unchanged. An administrator can filter products, inspect edited rows and review up to 16 edited products together. The editor never requests the till's database key or passcodes.

Use an isolated test till and a dedicated administrator certificate authority. Every client certificate issued by this authority has the rights of the single active administrator named in the configuration. Never use a public or general-purpose CA. Keep the CA signing key offline, store client private keys only on the administrator's device and keep the configuration outside the repository. Limit configuration and key access to the till account.

1. Install the web extra with `uv sync --locked --extra web`.
2. Start `uv run --locked --extra web napos --trial DIR` without the editor, finish first-start setup on the till (web requests fail until setup is complete), check the exact active administrator name (a new trial uses the case-sensitive default `Admin`) and quit.
3. Provide a TLS certificate for localhost in `server.pem`, its private key in `server.key`, the dedicated client CA certificate in `admin-ca.pem` and the active administrator name in `administrator.txt` in a private configuration folder. Import the administrator client certificate and its key in the local browser. The browser must trust the server certificate.
4. Start `uv run --locked --extra web napos --trial DIR --web-admin CONFIG` with the trial and configuration folders. Open `https://localhost:8443` (not `https://127.0.0.1:8443`) on the same machine. The listener binds only to IPv4 loopback, and any other `Host` header returns HTTP 403. Do not expose it via a proxy. If startup fails, errors are logged to `DIR/logs/napos.log` while the till continues to open with no on-screen dialog.
5. Review the exact changes. At the till, finish any checkout and return to Sign in. Approve the batch within two minutes. A new review replaces the previous one. Reload after a conflict or timeout to check what was saved.

To disable access, restart without the flag. To revoke a client, disable the listener and replace the dedicated CA and client certificates before restarting. Browser certificates are not individually attributed or revoked by the application.

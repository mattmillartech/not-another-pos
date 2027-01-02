# Version-Specific License & Change Date Ledger

This ledger records the application license, first public distribution date (and source revision), and fixed Change Date for each Not Another POS (NAPOS) version line.

- **Licensor (0.0.2+):** Matt Millar, carrying on business as Matt Millar Technology Solutions
- **Status note:** Adoption of standard `BUSL-1.1` and the Additional Use Grant is a project decision documented in Issue #479 (not a legal opinion).

## Version Ledger

| Version | Application License | First Public Distribution Date | Change Date | Change License | Notes |
| --- | --- | --- | --- | --- | --- |
| `0.0.1` | `GPL-3.0-or-later` | Legacy line (prior commits) | N/A (permanently open source) | `GPL-3.0-or-later` | Legacy GPL-3.0-or-later line. All existing GPL rights on `0.0.1` and prior commits are permanently preserved and never retroactively relicensed. |
| `0.0.2` | `BUSL-1.1` | `2027-01-02` | `2031-01-01` | `GPL-3.0-or-later` | First source-available `BUSL-1.1` version line (first public source commit `2a9b51e2757287b6350925e0dcdd2f84d8b32515` on PR #501, 2027-01-02 UTC). Fixed calendar Change Date `2031-01-01` (strictly within 4 years, never rolling). |

## Change Date Rules

1. **Per-version fixed date (never rolling):** Each `BUSL-1.1` version has its own fixed calendar `Change Date` tied to that version's first public distribution date (including public source PRs, not merely a later git tag). Once published, a version's Change Date is never extended or converted into a rolling window.
2. **Four-year ceiling:** Under unmodified `BUSL-1.1`, each version converts automatically to `GPL-3.0-or-later` on its `Change Date` or the fourth anniversary of its first publicly available distribution, whichever comes first.
3. **No retroactive relicensing:** Prior `0.0.1` commits and distributions remain permanently under `GPL-3.0-or-later`.
4. **Independent third-party components:** Bundled third-party components (`PySide6-Essentials` / `shiboken6` `LGPL-3.0-only`, Inter font `OFL-1.1`, `sqlcipher3` / SQLCipher / OpenSSL, CPython `PSF-2.0`, etc.) remain under their own independent licenses. See [`packaging/THIRD_PARTY_COMPLIANCE.md`](packaging/THIRD_PARTY_COMPLIANCE.md) and [`LICENSE`](LICENSE).
5. **No `TBD` placeholders in distributable artifacts or `main`:** Every `BUSL-1.1` version must carry an explicit ISO `YYYY-MM-DD` first public distribution date and fixed `YYYY-MM-DD` Change Date (`<= 4` years later) in both `LICENSE` and this ledger. Automated build, install, and CI gates reject `TBD`, unknown/inconsistent dates, and any mutation of the canonical `BUSL-1.1` license body.

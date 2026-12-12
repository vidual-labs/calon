# 22. License calon under the PolyForm Noncommercial License 1.0.0

- **Status:** Accepted
- **Date:** 2026-12-12
- **Supersedes:** 0002

## Context

ADR 0002 licensed calon under the GNU AGPL-3.0-or-later, so that anyone who ran a modified
calon as a hosted service had to share their changes. It did not stop a business from
running calon, modified or not, as a paid service without contributing anything back.

vidual labs now licenses its tools the same way: felt, lodgely and OpenFlow moved to the
PolyForm Noncommercial License 1.0.0 in December 2026, with commercial licenses sold
separately. calon is part of the same suite and is used next to OpenFlow and lodgely.

Every commit so far comes from the maintainers, so the project can change its license for
future versions. Versions already published under the AGPL stay available under it.

## Decision

From the next version on, calon is licensed under the **PolyForm Noncommercial License
1.0.0**. Noncommercial use (personal use, research, charities, schools, public bodies)
stays free. Commercial use needs a license from vidual.

- `LICENSE` holds the unmodified PolyForm text with its Required Notice. Above it, and not
  part of the license terms, are a non-binding ethical use statement, a note on commercial
  licensing, and a note that versions up to and including 0.3.0 remain AGPL.
- `pyproject.toml` carries the SPDX identifier `PolyForm-Noncommercial-1.0.0`.
- Outside contributions are accepted under a short grant in `CONTRIBUTING.md`: the
  contributor keeps the copyright and licenses the contribution to vidual labs under any
  terms, so it can ship under both the noncommercial and the commercial license. There is
  still no separate agreement to sign.

## Consequences

- calon is **source available, not open source**: the PolyForm Noncommercial License is not
  OSI-approved. README and package metadata say so.
- Businesses that want to run calon need a commercial license. This is the intended effect.
- The HTTP boundary from ADR 0002 still matters: integrating with calon over its API does
  not make the calling software a derivative work.
- Anyone may keep using, changing and sharing version 0.3.0 or earlier under the AGPL. Fixes
  made after the switch are not available under the AGPL.

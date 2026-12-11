# Security policy

ConveyorBench runs programs it does not trust and grades them, so its locked container, its scorers and its records
are security boundaries.

## Reporting a vulnerability

Report it privately through GitHub: on this repository's **Security** tab, choose **Report a vulnerability**. Please
do not open a public issue.

Say what you found, how to reproduce it and what it lets a program or a person do. Findings that let a controller
turn a failed day into a pass, read private exam days, or leave the locked container matter most.

## Scope

- the simulator, the scorer and the independent validator (`packages/`)
- the locked exam container and the sealed build workspace (`docker/`, `packages/cb-harness`)
- the replay viewer and the files it loads (`viewer/`)

Known findings and what is still open are in the [security audit](docs/security/AUDIT-2026-11.md).

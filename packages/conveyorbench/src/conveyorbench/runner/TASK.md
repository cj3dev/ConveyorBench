# Local controller execution

Local execution (`cb run`, `cb eval-dev`, `cb check`) is not a sandbox.
Controllers run as the caller and can read host files, undo file permissions,
access available networks, and escape process groups. Use trusted code only.
`network_namespace` reports whether a network namespace was created; it is not
an isolation guarantee. Namespace probes and local resource limits are best effort.
In-process debugging grants full host access and disables enforceable limits.

Official evaluation uses a hardened controller container with only the submission
mounted read-only. Hardened runc is for maintainer pilots. gVisor or a microVM is
required before third-party submissions. Rebuild the controller image whenever
SDK host, supervisor, submission rules, or bundled package source changes.

Reset has 30 seconds, each step 500 milliseconds, and a whole episode 600 seconds
(about 166 milliseconds per tick across 3,600 ticks). Limits end the episode.
The evaluator also has a shared submission wall-time budget across all scenarios,
retries, timeout confirmations, and determinism reruns.

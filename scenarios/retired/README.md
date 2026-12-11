# Historical public practice days

`practice-2026-10-22/` preserves the exact public generator 0.1 inputs used by
the gallery and aborted-replay fixtures. These days were public practice
material; they were never a private scored exam. They remain available so the
independent scorer can reproduce the old examples after generator corrections.

Current practice inputs live in `scenarios/dev/` and use generator 0.4. Scenario
IDs alone are not version identifiers: always match the canonical SHA-256 from
the replay or study plan. The gallery labels these examples as historical.

Historical practice, displayed replays and retired exams must never enter an
active exam roster. The release overlap check is performed against hashes of
public scenario content and replay headers before a set can be qualified.

`REPLAYS.sha256` also records two exact shift examples already shown
in the served gallery before 2026-10-29. Their IDs use `hidden-shift`; once
published, these days are retired from scoring. The registry exempts those exact file bytes
from the name-only hygiene warning. It never exempts a matching active exam ID,
scenario hash, layout or truck schedule. Keep this registry when reproducing
the public/private overlap audit; altered files lose the exemption.

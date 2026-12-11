"""Private operator ledger: reserve one candidate per generator version before drawing.

Rows contain public identities and key commitments only, never keys or scenarios.
The hash chain detects accidental edits, not an operator replacing the whole ledger.
Use one persistent private candidate parent directory for the release lineage.

One owner-approved exception exists: a single reference-only qualification revision
("0.4-q2") of generator 0.4. It is admitted by an explicit, hash-pinned authorization
receipt and recorded as two typed rows in the same chain (see ``docs/harness/
release-qualification.md``). Plain seven-column rows are never rewritten, and the
admission row is fsynced before any key is minted, so every later failure consumes
the revision. There is no force, ignore-ledger or reroll option.
"""

import fcntl
import hashlib
import json
import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass

HEX = re.compile(r"[0-9a-f]{64}")
LABEL = re.compile(r"[A-Za-z0-9._/-]{1,128}")
LIMIT = 1024 * 1024
RECEIPT_LIMIT = 16 * 1024

REVISION = "0.4-q2"
REVISION_GENERATOR = "factorybench.scenarios/0.4"
RECEIPT_FORMAT = "fb-q2-revision-authorization/0.1"
OWNER_DECISION = 13
ADMISSION = "@revision-admission/1"
REGISTRATION = "@revision-candidate/1"

# Receipt field -> kind. "hex" is 64 lowercase hex digits, "label" is a candidate name.
RECEIPT_FIELDS = {
    "format": RECEIPT_FORMAT,
    "revision": REVISION,
    "decision": OWNER_DECISION,
    "generator": REVISION_GENERATOR,
    "engine_source_sha256": "hex",
    "original_candidate": "label",
    "original_row_sha256": "hex",
    "parent_ledger_head_sha256": "hex",
    "protocol_sha256": "hex",
    "prior_protocol_sha256": "hex",
    "reference_manifest_sha256": "hex",
    "prior_reference_manifest_sha256": "hex",
    "owner_decision_sha256": "hex",
    "public_validation_verdict": "PASS",
    "public_validation_sha256": "hex",
    "revision_candidate": "label",
}
CONSTANTS = ("format", "revision", "decision", "public_validation_verdict")
DISTINCT = (
    "engine_source_sha256",
    "protocol_sha256",
    "prior_protocol_sha256",
    "reference_manifest_sha256",
    "prior_reference_manifest_sha256",
    "owner_decision_sha256",
    "public_validation_sha256",
)


class RevisionRefused(ValueError):
    """Refusal creates no candidate, keys, draws or ledger rows; messages contain only fixed text."""


@dataclass(frozen=True)
class RevisionAuthorization:
    """Validated receipt. Build it only with ``parse_revision_authorization``."""

    generator: str
    engine_source_sha256: str
    original_candidate: str
    original_row_sha256: str
    parent_ledger_head_sha256: str
    protocol_sha256: str
    prior_protocol_sha256: str
    reference_manifest_sha256: str
    prior_reference_manifest_sha256: str
    owner_decision_sha256: str
    public_validation_sha256: str
    revision_candidate: str


def _no_duplicates(pairs):
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError
    return dict(pairs)


def _refuse_constant(_):
    raise ValueError


def parse_revision_authorization(raw, pinned_sha256):
    """Strictly parse receipt bytes pinned by a hash the operator typed on the command line."""
    if not isinstance(pinned_sha256, str) or not HEX.fullmatch(pinned_sha256):
        raise RevisionRefused("revision receipt hash must be 64 lowercase hex digits")
    if not isinstance(raw, bytes) or len(raw) > RECEIPT_LIMIT:
        raise RevisionRefused("revision receipt is unreadable or too large")
    if hashlib.sha256(raw).hexdigest() != pinned_sha256:
        raise RevisionRefused("revision receipt does not match its pinned hash")
    try:
        data = json.loads(
            raw.decode("ascii"), object_pairs_hook=_no_duplicates, parse_constant=_refuse_constant
        )
    except ValueError:
        raise RevisionRefused("revision receipt is not strict ASCII JSON") from None
    if not isinstance(data, dict) or set(data) != set(RECEIPT_FIELDS):
        raise RevisionRefused("revision receipt fields are missing or unexpected")
    for key, rule in RECEIPT_FIELDS.items():
        value = data[key]
        if rule == "hex":
            valid = type(value) is str and HEX.fullmatch(value)
        elif rule == "label":
            valid = type(value) is str and LABEL.fullmatch(value)
        else:  # exact constant; type check rejects True == 1 and 13.0 == 13
            valid = type(value) is type(rule) and value == rule
        if not valid:
            raise RevisionRefused("revision receipt has a malformed or wrongly typed field")
    if len({data[key] for key in DISTINCT}) != len(DISTINCT):
        raise RevisionRefused("revision receipt reuses an identity; new and prior must differ")
    if data["revision_candidate"] == data["original_candidate"]:
        raise RevisionRefused("revision candidate must be a new name")
    return RevisionAuthorization(**{key: data[key] for key in RECEIPT_FIELDS if key not in CONSTANTS})


def load_revision_authorization(path, pinned_sha256):
    """Read a receipt without following symlinks, then verify it against the pinned hash."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise RevisionRefused("revision receipt is unreadable or too large") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise RevisionRefused("revision receipt is unreadable or too large")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            raw = stream.read(RECEIPT_LIMIT + 1)
    finally:
        os.close(fd)
    return parse_revision_authorization(raw, pinned_sha256)


def metadata(folder):
    """Read existing commitments, including candidates made before this ledger existed."""
    lines = (folder / "GENERATOR.txt").read_text(encoding="ascii").splitlines()
    if len(lines) != 2 or not lines[1].startswith("engine_source_sha256="):
        raise ValueError("invalid candidate generator identity")
    commits = {}
    for line in (folder / "KEY-COMMITMENTS.sha256").read_text(encoding="ascii").splitlines():
        digest, separator, name = line.partition("  ")
        if not separator or name in commits or not HEX.fullmatch(digest):
            raise ValueError("invalid candidate key commitment")
        commits[name] = digest
    if set(commits) != {"generation.key", "controller-seed.key"}:
        raise ValueError("incomplete candidate key commitments")
    return [
        lines[0],
        folder.name,
        lines[1].split("=", 1)[1],
        commits["generation.key"],
        commits["controller-seed.key"],
    ]


def _validate(fields):
    if (
        len(fields) != 5
        or not all(LABEL.fullmatch(s) for s in fields[:2])
        or not all(HEX.fullmatch(s) for s in fields[2:])
    ):
        raise ValueError("invalid candidate registration")


class _State:
    """Parsed ledger. ``rows`` maps candidate name -> [generator, name, source, gen, ctrl]."""

    def __init__(self):
        self.rows = {}
        self.row_hash = {}
        self.head = "0" * 64
        self.admission = None
        self.registered = False

    def apply(self, fields, digest):
        """Validate one row against everything before it, then record it. Raises on any doubt."""
        if not fields[0].startswith("@"):
            _validate(fields)
            if fields[1] in self.rows or (self.admission and fields[1] == self.admission["candidate"]):
                raise ValueError("candidate ledger integrity failure")
            self.rows[fields[1]] = list(fields)
            self.row_hash[fields[1]] = digest
        elif fields[0] == ADMISSION and len(fields) == 15 and self.admission is None:
            (
                _,
                revision,
                generator,
                original,
                original_row,
                parent,
                source,
                protocol,
                prior_protocol,
                manifest,
                prior_manifest,
                decision,
                owner,
                validation,
                candidate,
            ) = fields
            old = self.rows.get(original)
            if (
                revision != REVISION
                or generator != REVISION_GENERATOR
                or decision != str(OWNER_DECISION)
                or not all(
                    HEX.fullmatch(s)
                    for s in (
                        original_row,
                        parent,
                        source,
                        protocol,
                        prior_protocol,
                        manifest,
                        prior_manifest,
                        owner,
                        validation,
                    )
                )
                or not LABEL.fullmatch(original)
                or not LABEL.fullmatch(candidate)
                or old is None
                or old[0] != generator
                or old[2] != source
                or self.row_hash[original] != original_row
                or parent != self.head
                or candidate in self.rows
                or protocol == prior_protocol
                or manifest == prior_manifest
            ):
                raise ValueError("candidate ledger integrity failure")
            self.admission = {
                "candidate": candidate,
                "generator": generator,
                "source": source,
                "hash": digest,
            }
        elif fields[0] == REGISTRATION and len(fields) == 8 and self.admission and not self.registered:
            _, revision, generator, candidate, admission, source, generation, controller = fields
            if (
                revision != REVISION
                or generator != self.admission["generator"]
                or candidate != self.admission["candidate"]
                or admission != self.admission["hash"]
                or source != self.admission["source"]
                or candidate in self.rows
            ):
                raise ValueError("candidate ledger integrity failure")
            row = [generator, candidate, source, generation, controller]
            _validate(row)
            self.rows[candidate] = row
            self.row_hash[candidate] = digest
            self.registered = True
        else:
            raise ValueError("candidate ledger integrity failure")
        self.head = digest


def _parse(raw):
    state = _State()
    if len(raw) > LIMIT or (raw and not raw.endswith(b"\n")):
        raise ValueError("invalid candidate ledger")
    for line in raw.decode("ascii").splitlines():
        fields = line.split("\t")
        if len(fields) < 7 or (
            fields[-2] != state.head
            or hashlib.sha256("\t".join(fields[:-1]).encode("ascii")).hexdigest() != fields[-1]
        ):
            raise ValueError("candidate ledger integrity failure")
        state.apply(fields[:-2], fields[-1])
    return state


@contextmanager
def reserve_candidate(out, generator, *, revision=None, source=None):
    """Lock, import historical commitments, reject rerolls, then register the new keys.

    The caller creates the candidate and commitment files inside the context, before
    any scenario generation. A partial candidate fails closed on the next invocation.

    With ``revision`` (a validated ``RevisionAuthorization``) and the running engine's
    ``source`` hash, the one approved 0.4-q2 revision is admitted instead. Every check
    runs and the admission row is fsynced before this context yields, i.e. before any
    key exists. Raising inside the context never un-consumes the revision.
    """
    path = out.parent / "CANDIDATE-LEDGER.tsv"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a+b") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        os.fchmod(stream.fileno(), 0o600)
        stream.seek(0)
        raw = stream.read(LIMIT + 1)
        state = _parse(raw)
        pending = []

        def plan(fields):
            body = "\t".join([*fields, state.head]).encode("ascii")
            digest = hashlib.sha256(body).hexdigest()
            state.apply(list(fields), digest)  # validates before anything is queued
            pending.append(body + b"\t" + digest.encode("ascii") + b"\n")

        def flush():
            if pending:
                stream.write(b"".join(pending))
                stream.flush()
                os.fsync(stream.fileno())
                pending.clear()

        for folder in sorted(out.parent.iterdir()):
            if not folder.is_dir() or not (folder / "QUALIFICATION-STATUS.txt").exists():
                continue
            fields = metadata(folder)
            if folder.name in state.rows:
                if state.rows[folder.name] != fields:
                    raise ValueError("candidate commitments differ from ledger")
            elif state.admission and not state.registered and folder.name == state.admission["candidate"]:
                # A q2 candidate whose registration was interrupted: bind it, never reroll.
                plan([REGISTRATION, REVISION, fields[0], folder.name, state.admission["hash"], *fields[2:]])
            else:
                plan(fields)
        if revision is None:
            flush()
            if any(fields[0] == generator for fields in state.rows.values()):
                raise ValueError("this generator already has a binding private candidate; do not reroll")
        else:
            _admit(state, plan, out, generator, source, revision)
            flush()
            # A bootstrap ledger's file fsync does not make its new name durable.
            # Also sync the parent before the caller can create any keys or draw.
            parent_fd = os.open(out.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
        yield
        fields = metadata(out)
        if revision is None:
            plan(fields)
        else:
            plan([REGISTRATION, REVISION, fields[0], out.name, state.admission["hash"], *fields[2:]])
        flush()


def _admit(state, plan, out, generator, source, revision):
    """Refuse unless every identity matches; then queue the single admission row."""
    if state.admission is not None:
        raise RevisionRefused("the 0.4-q2 revision was already admitted and is consumed")
    if (
        generator != REVISION_GENERATOR
        or revision.generator != generator
        or source != revision.engine_source_sha256
    ):
        raise RevisionRefused("generator version or engine source differs from the authorization")
    if out.name != revision.revision_candidate or out.exists() or out.name in state.rows:
        raise RevisionRefused("revision candidate name is not a fresh authorized name")
    originals = [name for name, row in state.rows.items() if row[0] == generator]
    if originals != [revision.original_candidate]:
        raise RevisionRefused("ledger does not hold exactly the authorized original candidate")
    original = state.rows[revision.original_candidate]
    if original[2] != source or state.row_hash[revision.original_candidate] != revision.original_row_sha256:
        raise RevisionRefused("original ledger entry differs from the authorization")
    if state.head != revision.parent_ledger_head_sha256:
        raise RevisionRefused("ledger head differs from the authorized parent commitment")
    plan(
        [
            ADMISSION,
            REVISION,
            generator,
            revision.original_candidate,
            revision.original_row_sha256,
            revision.parent_ledger_head_sha256,
            source,
            revision.protocol_sha256,
            revision.prior_protocol_sha256,
            revision.reference_manifest_sha256,
            revision.prior_reference_manifest_sha256,
            str(OWNER_DECISION),
            revision.owner_decision_sha256,
            revision.public_validation_sha256,
            revision.revision_candidate,
        ]
    )

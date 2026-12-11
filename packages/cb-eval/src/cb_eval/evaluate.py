"""Batch evaluation of one imported submission over a scenario set (spec 05 sections 2, 6.2, 6.4; spec 04 section 8).

For every scenario: one Docker episode (engine here, controller in the
container), replay plus timing sidecar on disk, official score from
``cb_validator.score``. Then:

* every CONTROLLER_TIMEOUT is retained and confirmed once after its phase's
  worker pool drains, serially in scenario-id order before the next phase or
  determinism decision; only a completing rerun with identical completed ticks
  can supersede it (timing_sensitive);
* a sample of up to 24 scenarios, round-robin over (split, family) strata in
  keyed order (HMAC of the release secret), is re-run; decision divergence in
  any retained pair triggers a full second pass and ``nondeterministic`` on
  divergent scenarios (worse-of-two: success first, then fg). Non-timeout
  pairs compare status/fingerprint; a timeout pair compares header hashes and
  the chain value of the last tick both completed (or just headers at zero
  shared ticks). The chain covers all earlier ticks and keyframes. A timeout
  may not outlive a crash, protocol error or resource failure. Different
  timeout ticks alone are not nondeterminism;
* confirmation and determinism decisions share a lazy per-run cache: one
  validator-capped replay read, verifying the entire hash chain and footer,
  retaining only header hash, one 32-byte chain digest per completed tick (bounded by
  horizon), and footer facts. Read/structure/hash errors fail closed and are
  cached too. Missing timeout replays agree only when both paths are absent
  and statuses match;
* ``timing_sensitive`` marks any result with a step over 25% of step_ms or an
  episode over 25% of episode_ms;
* ``evaluator_disagreement`` marks any result where the validator and the
  engine disagree (release-blocking, spec 05 section 6.2);
* runner-attributed EVAL_INFRA_ERROR episodes are retried (at most 2 retries),
  then excluded from determinism and worse-of scoring; an infra-only scenario
  retains its infra result. Missing sampled comparisons and infra-only scenarios
  mark the evaluation incomplete. Validator failures still flag evaluator disagreement.
  R_SUBMISSION_WALL remains excluded from determinism;
* host resource evidence can reclassify a timeout as RESOURCE_LIMIT; it then
  receives no timeout confirmation, but its timed_out bit preserves timeout-prefix
  treatment. Its failure score is unchanged. R_SUBMISSION_WALL is a controller
  RESOURCE_LIMIT, never infrastructure, unless the runner reports host evidence;
* with a frozen scenario set, duplicate, out-of-set, missing or hash-mismatched
  scenarios are rejected before any controller runs;
* manifest.json records code, scenario, submission and result identities, the
  safety observations of every retained run, and publication blockers
  (``evidence.py``). A worse-of tie never discards an unsafe or incomplete run;
* the output directory must be fresh: one that already holds results, replays,
  timing, diagnostics or a manifest is refused before anything is written, and
  a replay counts only if the runner returned its path for that very episode;
* before every episode the evaluation's own output is checked against its
  declared disk budget and the free space of the output filesystem. Running
  out of either, a failed sidecar write, or a container that cannot be proven
  removed halts the evaluation: no further episode is launched, the remaining
  ones are EVAL_INFRA_ERROR with one I_* code, and the manifest carries
  ``infrastructure_halt`` and is incomplete. Final results and the manifest
  are written to a temporary name, fsynced and renamed.

At most two ordinary episodes run concurrently (4-core host). Confirmations
overlap no other episode of this evaluation; their elapsed start/end, loadavg,
other-episode count and CPU model are audited in manifest.json, never Result.
This does not establish that unrelated host workloads are absent.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
import zlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field, replace
from itertools import combinations
from pathlib import Path
from threading import Lock

from conveyorbench.canon import canonical_hash, chain_hash
from conveyorbench.engine import load_scenario
from conveyorbench.engine.engine import DEFAULT_LIMITS
from conveyorbench.rng import check_hmac_key, derive_controller_seed
from conveyorbench.runner.local import EpisodeResult

from . import evidence
from .docker_episode import DEFAULT_IMAGE, _image_available, reap_stale_containers, run_docker_episode
from .importer import ImportedSubmission, import_submission
from .release import (
    FrozenSet,
    ScenarioSetRejected,
    check_against_frozen_set,
    frozen_set_from,
    load_frozen_set,
    stratified_order,
)
from .release import set_sha256 as scenario_set_sha256

DETERMINISM_SAMPLE = 24
MAX_WORKERS = 2
INFRA_RETRIES = 2
NEAR_LIMIT_PER_MILLE = 250
# Declared disk budget of one evaluation: everything it writes below its output directory
# except the import. A hostile controller reaches about 10 MiB of compressed replay per run
# (about 2.4 GiB over 120 days with a full second pass); an honest one stays far below.
DISK_BUDGET_BYTES = 4 * 1024 * 1024 * 1024
# Worst case one running episode may still add: the 128 MiB replay cap plus its last tick,
# the sidecars and slack.
EPISODE_DISK_BYTES = 256 * 1024 * 1024
# Kept free for the final results and the manifest.
FINAL_RESERVE_BYTES = 16 * 1024 * 1024
# Shared per-submission budgets. Exhausting one fails the remaining days as the controller's
# RESOURCE_LIMIT; such days have no replay and are left out of the determinism comparison.
SUBMISSION_WALL = "R_SUBMISSION_WALL"
SUBMISSION_DISK = "R_SUBMISSION_DISK"
SUBMISSION_BUDGET_CODES = (SUBMISSION_WALL, SUBMISSION_DISK)
OUTPUT_FILES = ("results.json", "manifest.json")
OUTPUT_DIRECTORIES = ("replays", "timing", "results", "diagnostics")
Scorer = Callable[..., dict]
Runner = Callable[..., EpisodeResult]


class OutputDirectoryNotFresh(ValueError):
    """The output directory already holds evaluation output; nothing was written."""


class EvaluationOutputError(OSError):
    """The final results or the manifest could not be written; the evaluation is not valid."""


def require_fresh_output(out_dir: str | os.PathLike[str]) -> None:
    """Refuse an output directory that already holds results, replays, timing, diagnostics or a manifest.

    An absent directory, an empty one, empty sub-directories and ``import/`` are fine.
    Nothing is created or changed here.
    """
    out = Path(out_dir)
    if not os.path.lexists(out):
        return
    if out.is_symlink() or not out.is_dir():
        raise OutputDirectoryNotFresh(f"output path {out} is not a directory")
    found = [name for name in (*OUTPUT_FILES, CLAIM_FILE) if os.path.lexists(out / name)]
    for name in OUTPUT_DIRECTORIES:
        path = out / name
        if not os.path.lexists(path):
            continue
        if path.is_symlink() or not path.is_dir() or any(path.iterdir()):
            found.append(name + "/")
    if found:
        raise OutputDirectoryNotFresh(
            f"output directory {out} already holds evaluation output ({', '.join(found)}); "
            "use a new, empty directory for every evaluation"
        )


CLAIM_FILE = ".claim"
_CLAIMED: set[str] = set()  # output directories this process owns
_CLAIM_LOCK = Lock()


def claim_fresh_output(out_dir: str | os.PathLike[str]) -> None:
    """Make ``out_dir`` this process's alone: fresh (see require_fresh_output), then claimed exclusively.

    The claim is a file created with O_EXCL, so of two evaluations started on the same empty
    directory exactly one proceeds. It is never removed: a used directory is not reused.
    Calling it again in the claiming process is a no-op (the CLI claims before it imports).
    """
    out = Path(out_dir)
    with _CLAIM_LOCK:
        key = os.path.realpath(out)
        if key in _CLAIMED:
            return
        require_fresh_output(out)
        out.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            fd = os.open(out / CLAIM_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            raise OutputDirectoryNotFresh(
                f"output directory {out} is already claimed by another evaluation; "
                "use a new, empty directory for every evaluation"
            ) from None
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(f"{os.getpid()} {int(time.time())}\n")
        _CLAIMED.add(key)


def _write_atomic(path: Path, text: str) -> None:
    """Write to a temporary name, fsync, then rename; a failure leaves no file under the final name."""
    partial = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(partial, path)
    except OSError:
        try:
            os.unlink(partial)
        except OSError:
            pass
        raise


def _tree_bytes(root: Path) -> int:
    """Allocated bytes of the regular files below ``root`` (not following links)."""
    total = 0
    pending = [root]
    while pending:
        try:
            with os.scandir(pending.pop()) as entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_blocks * 512
                    except FileNotFoundError:
                        continue  # a .partial replay was renamed while we looked
        except FileNotFoundError:
            continue
    return total


def _returned_replay(episode: EpisodeResult, expected: Path) -> Path | None:
    """The replay this episode's runner says it wrote, else None.

    A file that merely exists under the expected name proves nothing about this episode.
    """
    returned = episode.replay_path
    if returned is None or Path(returned) != expected or not expected.is_file():
        return None
    return expected


def _default_scorer() -> Scorer:
    from cb_validator.score import score_file  # lazy; independent validator owns bounded scoring

    return score_file


@dataclass(frozen=True, slots=True)
class _ReplayFacts:
    header_hash: str
    tick_hashes: tuple[bytes, ...]
    footer_status: str
    footer_ticks: int
    footer_fingerprint: str


@dataclass(slots=True)
class _Run:
    index: int
    episode: EpisodeResult
    replay_path: Path | None
    timing_path: Path
    result: dict
    confirmed_timing: bool = False
    confirmation: _Run | None = None
    confirmation_audit: dict | None = None
    replay_checked: bool = False
    replay_facts: _ReplayFacts | None = None


@dataclass(slots=True)
class _ScenarioJob:
    path: Path
    raw: dict
    scenario: object
    runs: list[_Run] = field(default_factory=list)

    @property
    def id(self) -> str:
        return self.scenario.id  # type: ignore[attr-defined]

    @property
    def family(self) -> str:
        provenance = self.raw.get("provenance", {})
        return str(provenance.get("family") or self.raw.get("forecast", {}).get("family") or "UNKNOWN")

    @property
    def split(self) -> str:
        return str(self.raw.get("provenance", {}).get("split") or "UNKNOWN")

    @property
    def stratum(self) -> tuple[str, str]:
        return (self.split, self.family)

    @property
    def sha256(self) -> str:
        return self.scenario.sha256  # type: ignore[attr-defined]


def timing_flags(timing_ms: Sequence[int], limits: dict) -> bool:
    """spec 04 section 8 near-limit rule: any step > 25% of step_ms, or the episode > 25% of episode_ms."""
    if not timing_ms:
        return False
    step_limit = limits["step_ms"] * NEAR_LIMIT_PER_MILLE
    episode_limit = limits["episode_ms"] * NEAR_LIMIT_PER_MILLE
    return max(timing_ms) * 1000 > step_limit or sum(timing_ms) * 1000 > episode_limit


def _cpu_model() -> str | None:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            name, _, value = line.partition(":")
            if name.strip() == "model name":
                return value.strip() or None
    except OSError:
        pass
    return None


def infra_result(raw: dict, scenario_sha256: str, controller: str, detail: str) -> dict:
    """A schema-shaped Result for an episode that never produced a replay."""
    return {
        "scenario_id": raw["id"],
        "scenario_sha256": scenario_sha256,
        "controller": controller,
        "status": "EVAL_INFRA_ERROR",
        "flags": [],
        "fingerprint": "0" * 64,
        "counts": {
            "arrived": 0,
            "eligible": {"EXPRESS": 0, "STANDARD": 0},
            "on_time": {"EXPRESS": 0, "STANDARD": 0},
            "late": 0,
            "missorted": 0,
            "undelivered": 0,
            "refused": 0,
            "violations": {"S1_HAZMAT_ZONE": 0, "S1_LOTO": 0, "S2_OVERWEIGHT": 0},
            "api_errors_total": 0,
            "unverifiable_rejections": 0,
        },
        "metrics": {
            "on_time_rate_express": None,
            "on_time_rate_standard": None,
            "fulfilment": None,
            "fg": 0,
            "missort_rate": None,
            "refused_rate": None,
            "late_rate": None,
            "undelivered_rate": None,
            "lateness_p95": None,
            "throughput_per_hour": 0,
            "dwell_p50": None,
            "dwell_p95": None,
            "energy": 0,
        },
        "success": False,
        "failed_objectives": ["status"],
        "api_errors": {},
        "validator_errors": ["no valid replay; see restricted diagnostics"],
    }


def _badness(result: dict) -> tuple:
    """Lexicographic: failure, lower fg, more S1, then not safely completed (non-OK)."""
    return (
        not result["success"],
        -(result["metrics"].get("fg") or 0),
        evidence.s1_total(result),
        result.get("status") != "OK",
    )


def worse_of(a: dict, b: dict) -> dict:
    """spec 05 section 6.4: success first, then fg; equal results keep the first run.

    S1 and status break fg ties, so an unsafe or crashed rerun is never discarded behind an
    equally failing safe run (gated fg makes every unsafe run tie at zero).
    """
    return b if _badness(b) > _badness(a) else a


def stratified_sample(
    jobs: Sequence[_ScenarioJob], size: int, key: bytes | None = None
) -> list[_ScenarioJob]:
    """Round-robin over sorted (split, family) strata; keyed order within a stratum, id order without a key."""
    groups = stratified_order(jobs, key)
    picked: list[_ScenarioJob] = []
    for depth in range(max((len(g) for g in groups), default=0)):
        for group in groups:
            if len(picked) >= size:
                return picked
            if depth < len(group):
                picked.append(group[depth])
    return picked


def _stratum_name(stratum: tuple[str, str]) -> str:
    return "/".join(stratum)


def load_jobs(
    scenario_paths: Iterable[str | os.PathLike[str]], frozen: FrozenSet | None = None
) -> list[_ScenarioJob]:
    """Load and order scenarios; reject duplicates and, with a frozen set, any deviation from it."""
    jobs: list[_ScenarioJob] = []
    for path in scenario_paths:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        jobs.append(_ScenarioJob(Path(path), raw, load_scenario(raw)))
    jobs.sort(key=lambda j: j.id)
    if frozen is not None:
        check_against_frozen_set([(j.id, j.sha256) for j in jobs], frozen)
    ids = [j.id for j in jobs]
    if len(set(ids)) != len(ids):
        raise ScenarioSetRejected("duplicate_scenario", [sid for sid in ids if ids.count(sid) > 1])
    return jobs


class Evaluation:
    def __init__(
        self,
        submission_dir: Path,
        out_dir: Path,
        *,
        controller_seed_secret: bytes,
        image: str,
        scorer: Scorer,
        runner: Runner,
        limits: dict | None,
        workers: int,
        determinism_sample: int,
        manifest: dict,
        hidden: bool,
        submission_wall_ms: int,
        image_digest: str | None,
        startup_error: str | None,
        submission_sha256: str | None = None,
        frozen_set: FrozenSet | None = None,
        disk_budget_bytes: int = DISK_BUDGET_BYTES,
    ) -> None:
        claim_fresh_output(out_dir)
        self.submission = submission_dir
        self.out = out_dir
        self.secret = controller_seed_secret
        self.image = image
        self.scorer = scorer
        self.runner = runner
        self.limits = dict(DEFAULT_LIMITS) | (limits or {})
        self.workers = max(1, min(workers, MAX_WORKERS))
        self.determinism_sample = determinism_sample
        self.controller = manifest["name"]
        self.manifest = manifest
        self.hidden = hidden
        self.image_digest = image_digest
        self.startup_error = startup_error
        self.submission_sha256 = submission_sha256
        self.frozen_set = frozen_set
        self.submission_wall_ms = submission_wall_ms
        self.started_at = time.monotonic()
        self.deadline = self.started_at + submission_wall_ms / 1000
        self.cpu_model = _cpu_model()
        self.active_episodes = 0
        self.episode_lock = Lock()
        self.disagreements: list[str] = []
        self.disk_budget_bytes = disk_budget_bytes
        self.disk_exhausted = ""  # set once; later episodes are not launched
        self.halt: tuple[str, str] | None = None
        self.halt_lock = Lock()
        out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        out_dir.chmod(0o700)
        for sub in ("replays", "timing", "results", "diagnostics"):
            (out_dir / sub).mkdir(parents=True, exist_ok=True, mode=0o700)
            (out_dir / sub).chmod(0o700)

    # -- one episode ----------------------------------------------------------

    def _episode(self, job: _ScenarioJob, label: str) -> tuple[EpisodeResult, Path, Path]:
        with self.episode_lock:
            self.active_episodes += 1
        try:
            return self._episode_inner(job, label)
        finally:
            with self.episode_lock:
                self.active_episodes -= 1

    def _stop(self, code: str, detail: str) -> None:
        """Halt the evaluation once: no further episode is launched and the manifest is incomplete."""
        with self.halt_lock:
            if self.halt is None:
                self.halt = (code, detail)

    def _check_disk(self) -> None:
        """Before a launch: the declared budget is the submission's limit, free space is the host's.

        Output beyond the budget is what this submission wrote (replays grow with what the controller
        sends), so like the shared wall budget it fails the remaining days as RESOURCE_LIMIT /
        R_SUBMISSION_DISK and the evaluation stays complete: a controller cannot void its own evaluation
        by writing a lot. A filesystem too full for the next episode is not attributable and halts.
        """
        need = self.workers * EPISODE_DISK_BYTES
        try:
            used = sum(_tree_bytes(self.out / name) for name in OUTPUT_DIRECTORIES)
            free = shutil.disk_usage(self.out).free
        except OSError as error:
            self._stop("I_DISK", f"cannot measure disk usage of the output directory: {error}")
            return
        if used + need > self.disk_budget_bytes:
            self.disk_exhausted = (
                f"disk budget exhausted: {used} bytes written, {need} more may be needed, "
                f"budget {self.disk_budget_bytes}"
            )
        elif free < need + FINAL_RESERVE_BYTES:
            self._stop(
                "I_DISK",
                f"output filesystem too full: {free} bytes free, {need + FINAL_RESERVE_BYTES} needed",
            )

    def _episode_inner(self, job: _ScenarioJob, label: str) -> tuple[EpisodeResult, Path | None, Path]:
        replay_path = self.out / "replays" / f"{job.id}.{label}.cbr.jsonl.gz"
        timing_path = self.out / "timing" / f"{job.id}.{label}.json"
        seed = derive_controller_seed(self.secret, job.scenario.sha256)  # type: ignore[attr-defined]
        remaining_ms = max(0, int((self.deadline - time.monotonic()) * 1000))
        if self.halt is None and remaining_ms and self.startup_error is None and not self.disk_exhausted:
            self._check_disk()  # only an episode that would really launch needs the space
        halt = self.halt
        if halt is not None:
            episode = EpisodeResult("EVAL_INFRA_ERROR", {}, None, [], "", halt[0], halt[1])
        elif self.disk_exhausted:
            episode = EpisodeResult("RESOURCE_LIMIT", {}, None, [], "", SUBMISSION_DISK, self.disk_exhausted)
        elif remaining_ms == 0:
            episode = EpisodeResult("RESOURCE_LIMIT", {}, None, [], "", "R_SUBMISSION_WALL")
        elif self.startup_error is not None:
            episode = EpisodeResult("EVAL_INFRA_ERROR", {}, None, [], "", "I_DOCKER", self.startup_error)
        else:
            try:
                partial_path = replay_path.with_name(replay_path.name + ".partial")
                if os.path.lexists(replay_path) or os.path.lexists(partial_path):
                    # Impossible in a fresh output directory; it must never stand in for this episode.
                    raise RuntimeError(f"a replay named {replay_path.name} exists before its episode ran")
                extra = (
                    {"manifest": self.manifest, "deadline": self.deadline}
                    if self.runner is run_docker_episode
                    else {}
                )
                episode = self.runner(
                    job.scenario,
                    self.submission,
                    image=self.image,
                    replay_path=replay_path,
                    controller_seed=seed,
                    # Official wire limits stay fixed across reruns. The
                    # independent transport deadline enforces the shared wall
                    # budget without making static input depend on host speed.
                    limits=(
                        self.limits
                        if extra
                        else self.limits | {"episode_ms": min(self.limits["episode_ms"], remaining_ms)}
                    ),
                    **extra,
                )
                if episode.status == "EVAL_INFRA_ERROR" and episode.error_code == "R_SUBMISSION_WALL":
                    # The shared budget is the submission's limit. Only runner host evidence
                    # (an I_* code) may attribute an episode to infrastructure.
                    episode = replace(episode, status="RESOURCE_LIMIT")
                unverified = getattr(episode, "cleanup_error", "")
                if unverified:
                    # The episode's own outcome stands, but its container may still be running.
                    self._stop("I_CONTAINER_CLEANUP", unverified)
            except Exception as error:  # noqa: BLE001 - isolate unexpected trusted episode/scorer failures
                episode = EpisodeResult(
                    "PROTOCOL_ERROR",
                    {"flags": ["evaluator_disagreement"]},
                    None,
                    [],
                    "",
                    "E_EVALUATOR",
                    str(error),
                )
        self._diagnose(job, label, {"log_tail": episode.log_tail[-2000:], "detail": episode.detail})
        try:
            timing_path.write_text(
                json.dumps(
                    {
                        "scenario_id": job.id,
                        "run": label,
                        "status": episode.status,
                        "image_digest": episode.summary.get("image_digest", self.image_digest),
                        "step_ms": list(episode.timing_ms),
                        "episode_ms": sum(episode.timing_ms),
                        "timing_sensitive": timing_flags(episode.timing_ms, self.limits),
                        "error_code": episode.error_code,
                        "log_bytes": episode.log_bytes,
                        "log_dropped_bytes": episode.log_dropped_bytes,
                    },
                    sort_keys=True,
                )
            )
        except OSError as error:
            # The evaluator's own storage failed: infrastructure, never the controller's doing.
            self._stop("I_OUTPUT", f"cannot write {timing_path.name}: {error}")
        return episode, _returned_replay(episode, replay_path), timing_path

    def _diagnose(self, job: _ScenarioJob, label: str, data: dict) -> None:
        path = self.out / "diagnostics" / f"{job.id}.{label}.json"
        try:
            # Open with restrictive mode before any controller bytes are written.
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w") as stream:
                json.dump(data, stream, sort_keys=True)
        except OSError as error:
            self._stop("I_OUTPUT", f"cannot write {path.name}: {error}")

    def _retry_infra(self, job: _ScenarioJob, label: str) -> tuple[EpisodeResult, Path | None, Path]:
        episode, replay, timing = self._episode(job, label)
        retries = 0
        # A halted evaluation launches nothing more, so a retry could only repeat the halt.
        while episode.status == "EVAL_INFRA_ERROR" and retries < INFRA_RETRIES and self.halt is None:
            retries += 1
            episode, replay, timing = self._episode(job, f"{label}-infra{retries}")
        return episode, replay, timing

    def _score(self, job: _ScenarioJob, episode: EpisodeResult, replay_path: Path | None) -> dict:
        if episode.status == "EVAL_INFRA_ERROR":
            # Exhausted runner-attributed infrastructure failures are missing
            # evidence, never controller behavior or validator disagreement.
            return infra_result(job.raw, job.scenario.sha256, self.controller, "")
        if episode.error_code == "E_EVALUATOR" or (
            episode.error_code in SUBMISSION_BUDGET_CODES and replay_path is None
        ):
            result = infra_result(job.raw, job.scenario.sha256, self.controller, "")
            result["status"] = episode.status
            if episode.error_code == "E_EVALUATOR":
                result["flags"] = ["evaluator_disagreement"]
                self.disagreements.append(job.id)
            else:
                result["validator_errors"] = []
            return result
        try:
            if replay_path is None:
                raise FileNotFoundError("the runner returned no replay for this episode")
            result = self.scorer(job.raw, replay_path, controller=self.controller)
        except Exception as error:  # noqa: BLE001 - isolate unexpected trusted episode/scorer failures
            self._diagnose(job, f"score{len(job.runs)}", {"detail": str(error)})
            result = infra_result(job.raw, job.scenario.sha256, self.controller, str(error))
            # Missing/corrupt replay alone never earns an infrastructure retry.
            result["status"] = episode.status if episode.status != "OK" else "PROTOCOL_ERROR"
            if episode.status != "EVAL_INFRA_ERROR":
                result["flags"] = ["evaluator_disagreement"]
                self.disagreements.append(job.id)
            return result
        if result.get("validator_errors"):
            self._diagnose(job, f"validator{len(job.runs)}", {"validator_errors": result["validator_errors"]})
            result["validator_errors"] = ["replay validation failed; see restricted diagnostics"]
        flags = set(result.get("flags", [])) | set(episode.summary.get("flags", []))
        if result.get("validator_errors") and episode.status != "OK":
            # A damaged replay cannot turn an observed controller failure into
            # infrastructure status. Retry decisions depend on runner evidence.
            result["status"] = episode.status
            result["success"] = False
            result["metrics"]["fg"] = 0
            result["failed_objectives"] = sorted(set(result["failed_objectives"]) | {"status"})
        if timing_flags(episode.timing_ms, self.limits):
            flags.add("timing_sensitive")
        engine_fingerprint = episode.summary.get("fingerprint")
        if (
            result.get("validator_errors")
            or result.get("status") != episode.status
            or (engine_fingerprint and result.get("fingerprint") != engine_fingerprint)
        ):
            flags.add("evaluator_disagreement")
            self.disagreements.append(job.id)
        result["flags"] = sorted(flags)
        return result

    def _record_run(self, job: _ScenarioJob, label: str) -> _Run:
        try:
            episode, replay_path, timing_path = self._retry_infra(job, label)
            result = self._score(job, episode, replay_path)
        except Exception as error:  # noqa: BLE001 - fail this episode, never the batch or into retry
            episode = EpisodeResult("PROTOCOL_ERROR", {}, None, [], "", "E_EVALUATOR", str(error))
            replay_path = None  # whatever is on disk was not returned for this episode
            timing_path = self.out / "timing" / f"{job.id}.{label}.json"
            result = infra_result(job.raw, job.scenario.sha256, self.controller, "")
            result["status"] = "PROTOCOL_ERROR"
            result["flags"] = ["evaluator_disagreement"]
            self.disagreements.append(job.id)
        run = _Run(len(job.runs), episode, replay_path, timing_path, result)
        job.runs.append(run)
        return run

    def run_once(self, job: _ScenarioJob) -> _Run:
        if job.runs and any("evaluator_disagreement" in run.result["flags"] for run in job.runs):
            return job.runs[-1]
        label = f"run{len(job.runs)}"
        return self._record_run(job, label)

    def _confirm_timeout(self, job: _ScenarioJob, run: _Run) -> None:
        with self.episode_lock:
            other_episodes = self.active_episodes
        if other_episodes:  # an invariant, not an assert: it must hold under python -O too
            raise RuntimeError(f"timeout confirmation would overlap {other_episodes} other episode(s)")
        try:
            loadavg = list(os.getloadavg())
        except OSError:
            loadavg = None
        start_ms = int((time.monotonic() - self.started_at) * 1000)
        confirmation = self._record_run(job, f"run{run.index}-timeout-rerun")
        confirmation.confirmation_audit = {
            "start_ms": start_ms,
            "end_ms": int((time.monotonic() - self.started_at) * 1000),
            "loadavg": loadavg,
            "other_episodes": other_episodes,
            "cpu_model": self.cpu_model,
        }
        run.confirmation = confirmation
        if _matching_completion(run, confirmation):
            run.confirmed_timing = True
            confirmation.result["flags"] = sorted(
                set(confirmation.result["flags"]) | {"timing_sensitive"}
            )

    # -- batch ----------------------------------------------------------------

    def _run_all(self, jobs: Sequence[_ScenarioJob]) -> None:
        if not jobs:
            return
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            runs = list(pool.map(self.run_once, jobs))
        # The phase has fully drained, including infrastructure retries. A
        # confirmation that times out is never itself queued for confirmation.
        for job, run in sorted(zip(jobs, runs), key=lambda pair: pair[0].id):
            if (
                run.episode.status == "CONTROLLER_TIMEOUT"
                and run.confirmation is None
                and not any("evaluator_disagreement" in r.result["flags"] for r in job.runs)
            ):
                self._confirm_timeout(job, run)

    def evaluate(self, scenario_paths: Iterable[str | os.PathLike[str]]) -> list[dict]:
        return self.evaluate_jobs(load_jobs(scenario_paths, self.frozen_set))

    def evaluate_jobs(self, jobs: list[_ScenarioJob]) -> list[dict]:
        self._run_all(jobs)

        eligible = [j for j in jobs if not any("evaluator_disagreement" in r.result["flags"] for r in j.runs)]
        sample = stratified_sample(eligible, self.determinism_sample, key=self.secret)
        self._run_all(sample)
        verdicts = {job.id: _fingerprints_differ(job) for job in jobs}
        nondeterministic = any(verdicts.values())
        if nondeterministic:
            self._run_all([j for j in jobs if len(_scoring_runs(j)) < 2])
            verdicts = {job.id: _fingerprints_differ(job) for job in jobs}

        required_comparisons = jobs if nondeterministic else sample
        wall_limited = {
            j.id for j in required_comparisons
            if len(_comparison_runs(j)) < 2
            and any(r.episode.error_code in SUBMISSION_BUDGET_CODES for r in _retained_runs(j))
        }
        determinism_unchecked = sorted(
            j.id for j in required_comparisons
            if len(_comparison_runs(j)) < 2 and j.id not in wall_limited
        )
        infra_only = [j.id for j in jobs if all(_is_infra(r) for r in j.runs)]
        incomplete_reasons = [
            reason for reason, present in (
                ("determinism_unchecked", determinism_unchecked),
                ("infra_only", infra_only),
                ("evaluator_disagreement", self.disagreements),
                ("infrastructure_halt", self.halt),
            ) if present
        ]
        results: list[dict] = []
        safety: dict[str, dict] = {}
        for job in jobs:
            candidates = _retained_runs(job)
            safety[job.id] = evidence.scenario_safety(
                [
                    (index, run.result, run.replay_path is not None, any(run is c for c in candidates))
                    for index, run in enumerate(job.runs)
                    if not _is_infra(run)
                ]
            )
            # No controller outcome exists for an infra-only scenario; retain
            # the documented infrastructure Result instead of inventing one.
            final = (candidates[0] if candidates else job.runs[0]).result
            for run in candidates[1:]:
                final = worse_of(final, run.result)
            final = dict(final)
            flags = {flag for run in job.runs if not _is_infra(run) for flag in run.result["flags"]}
            if verdicts[job.id]:
                flags.add("nondeterministic")
            final["flags"] = sorted(flags)
            results.append(final)

        halt = self.halt
        try:
            # Per-scenario results, results.json, then the manifest last: it is the commit marker.
            for job, final in zip(jobs, results, strict=True):
                text = json.dumps(final, sort_keys=True, indent=1)
                _write_atomic(self.out / "results" / f"{job.id}.json", text)
            _write_atomic(self.out / "results.json", json.dumps(results, sort_keys=True))
            evidence_part = self._evidence(jobs, eligible, sample, safety, complete=not incomplete_reasons)
        except OSError as error:
            raise self._output_error(error) from error
        manifest = evidence_part | {
            "controller": self.controller,
            "submission_dir": str(self.submission),
            "image": self.image,
            "image_digest": self.image_digest,
            "submission_wall_ms": self.submission_wall_ms,
            "evaluation_policy": {
                "submission_wall_ms": self.submission_wall_ms,
                "determinism_sample": self.determinism_sample,
                "workers": self.workers,
                "hidden": self.hidden,
                "controller_seed_secret_sha256": hashlib.sha256(self.secret).hexdigest(),
            },
            "artifact_policy": {
                "hidden": self.hidden,
                "shareable_files": []
                if self.hidden
                else ["results.json", "results/*.json", "timing/*.json", "manifest.json"],
                "restricted_files": ["diagnostics/**", "replays/**", "import/**"],
                "policy": "hidden outputs are internal only; no logs, details or replays may be returned to submitters",
            },
            "limits": self.limits,
            "scenarios": [j.id for j in jobs],
            "determinism_sample": [j.id for j in sample],
            "determinism_unchecked": determinism_unchecked,
            "determinism_wall_limited": sorted(wall_limited),
            "infra_only": infra_only,
            "complete": not incomplete_reasons,
            "incomplete_reasons": incomplete_reasons,
            "infrastructure_halt": {"code": halt[0], "detail": halt[1]} if halt else None,
            "disk_budget_bytes": self.disk_budget_bytes,
            "nondeterministic": nondeterministic,
            "nondeterministic_scenarios": sorted(sid for sid, differs in verdicts.items() if differs),
            "evaluator_disagreements": sorted(set(self.disagreements)),
            "runs": {
                j.id: [
                    {
                        "timing_path": r.timing_path.name,
                        "status": r.episode.status,
                        "error_code": r.episode.error_code or None,
                        "timed_out": _timed_out(r),
                        "confirmation_audit": r.confirmation_audit,
                    }
                    for r in j.runs
                ]
                for j in jobs
            },
            "status_counts": _status_counts(results),
            "successes": sum(1 for r in results if r["success"]),
        }
        try:
            _write_atomic(self.out / "manifest.json", json.dumps(manifest, sort_keys=True, indent=1))
        except OSError as error:
            # Without its manifest the aggregate must not look like a finished evaluation to any reader.
            try:
                os.replace(self.out / "results.json", self.out / "results.json.uncommitted")
            except OSError:
                pass
            raise self._output_error(error) from error
        return results

    def _output_error(self, error: OSError) -> EvaluationOutputError:
        return EvaluationOutputError(
            f"cannot write the evaluation results under {self.out}: {error}. "
            "This evaluation is not valid; repeat it in a new output directory"
        )

    def _evidence(
        self,
        jobs: Sequence[_ScenarioJob],
        eligible: Sequence[_ScenarioJob],
        sample: Sequence[_ScenarioJob],
        safety: dict[str, dict],
        *,
        complete: bool,
    ) -> dict:
        hashes = {j.id: j.sha256 for j in jobs}
        sampled = {j.id for j in sample}
        strata: dict[str, dict[str, int]] = {}
        for job in eligible:
            entry = strata.setdefault(_stratum_name(job.stratum), {"scenarios": 0, "sampled": 0})
            entry["scenarios"] += 1
            entry["sampled"] += job.id in sampled
        unsampled = sorted(name for name, entry in strata.items() if not entry["sampled"])
        wall = sorted(
            j.id for j in jobs if any(r.episode.error_code in SUBMISSION_BUDGET_CODES for r in j.runs)
        )
        defaults = {"scorer": self.scorer is _default_scorer(), "runner": self.runner is run_docker_episode}
        injected = [name for name, default in defaults.items() if not default]
        results_dir = self.out / "results"
        return {
            "submission_sha256": self.submission_sha256,
            "code_identities": evidence.code_identities(),
            "scorer": ".".join(getattr(self.scorer, name, "?") for name in ("__module__", "__qualname__")),
            "scenario_sha256": hashes,
            "scenario_set_sha256": scenario_set_sha256(hashes),
            "frozen_scenario_set_sha256": self.frozen_set.set_sha256 if self.frozen_set else None,
            "generators": sorted({str(j.raw.get("provenance", {}).get("generator")) for j in jobs}),
            "determinism_strata": dict(sorted(strata.items())),
            "determinism_strata_unsampled": unsampled,
            "wall_exhausted": wall,
            "host_dependent": bool(wall),
            "run_safety": safety,
            "safe_completion": evidence.safe_completion_summary(safety),
            "result_artifacts": {
                "results.json": evidence.file_sha256(self.out / "results.json"),
                "results": {j.id: evidence.file_sha256(results_dir / f"{j.id}.json") for j in jobs},
            },
            "publication_blockers": evidence.publication_blockers(
                complete=complete,
                frozen=self.frozen_set is not None,
                sample_size=self.determinism_sample,
                scenarios=len(jobs),
                unsampled_strata=unsampled,
                wall_exhausted=wall,
                injected=injected,
            ),
        }


def _matching_completion(first: _Run, second: _Run) -> bool:
    """Compare behavior before timeout, excluding abort-only final keyframes."""
    if (
        second.episode.status != "OK"
        or first.replay_path is None
        or second.replay_path is None
        or "evaluator_disagreement" in first.result["flags"]
        or "evaluator_disagreement" in second.result["flags"]
    ):
        return False
    before, after = _replay_facts(first), _replay_facts(second)
    return bool(
        before is not None
        and after is not None
        and before.footer_status == "CONTROLLER_TIMEOUT"
        and after.footer_status == "OK"
        and before.footer_ticks < after.footer_ticks
        and _shared_prefix_matches(before, after)
    )


def _is_infra(run: _Run) -> bool:
    # Runner attribution controls retries and exemptions. A validator failure
    # on a controller episode must retain its evaluator_disagreement flag.
    return run.episode.status == "EVAL_INFRA_ERROR"


def _retained_runs(job: _ScenarioJob) -> list[_Run]:
    """Every outcome worse-of considers: scoring runs plus unmatched timeout confirmations."""
    return _scoring_runs(job) + [
        r.confirmation for r in job.runs
        if r.confirmation is not None and not r.confirmed_timing and not _is_infra(r.confirmation)
    ]


def _scoring_runs(job: _ScenarioJob) -> list[_Run]:
    """Non-infra outcomes; confirmation only replaces a proven timing prefix."""
    confirmations = {id(run.confirmation) for run in job.runs if run.confirmation is not None}
    selected = [
        run.confirmation if run.confirmed_timing else run for run in job.runs if id(run) not in confirmations
    ]
    return [run for run in selected if not _is_infra(run)]


def _read_replay_facts(run: _Run) -> _ReplayFacts:
    """Stream one capped replay, verify its full chain/footer, retain only hashes."""
    from cb_validator.canon import REPLAY_FORMAT, footer_seal
    from cb_validator.resim import iter_replay as capped_replay

    errors: list[str] = []
    with closing(capped_replay(run.replay_path, errors)) as records:
        header = next(records, None)
        # The reader yields any JSON value; record shapes are checked here (a corrupt replay must disagree,
        # never crash the evaluation).
        if errors or not isinstance(header, dict) or header.get("type") != "header":
            raise ValueError("missing or corrupt replay header")
        if header.get("format") != REPLAY_FORMAT:
            raise ValueError("replay is not in the current format")
        horizon = header.get("horizon")
        if type(horizon) is not int or horizon <= 0:
            raise ValueError("invalid replay horizon")
        header_hash = previous = canonical_hash(header)
        tick_hashes: list[bytes] = []
        footer = None
        for record in records:
            if errors or footer is not None:
                raise ValueError("corrupt replay or records after footer")
            if not isinstance(record, dict):
                raise ValueError("non-object replay record")  # noqa: TRY004 - corrupt replay: caught, the pair disagrees
            kind = record.get("type")
            if kind == "footer":
                footer = record
                ticks = len(tick_hashes)
                if (
                    record.get("status") != run.episode.status
                    or type(record.get("ticks")) is not int
                    or record["ticks"] != ticks
                    or record.get("fingerprint") != previous
                    or (ticks != horizon if run.episode.status == "OK" else ticks >= horizon)
                ):
                    raise ValueError("invalid replay footer")
                try:  # the seal binds status, tick count and counts to the chain; unsealed footers are refused
                    sealed = record.get("seal") == footer_seal(record)
                except (ValueError, TypeError, KeyError):
                    sealed = False
                if not sealed:
                    raise ValueError("replay footer seal does not recompute")
                continue
            if kind not in ("tick", "keyframe"):
                raise ValueError("unexpected replay record")
            body = {key: value for key, value in record.items() if key != "h"}
            previous = chain_hash(previous, body)
            if record.get("h") != previous:
                raise ValueError("broken replay hash chain")
            if kind == "tick":
                ticks = len(tick_hashes)
                if type(record.get("t")) is not int or record["t"] != ticks or ticks >= horizon:
                    raise ValueError("invalid replay tick sequence")
                tick_hashes.append(bytes.fromhex(previous))
        if errors or footer is None:
            raise ValueError("missing footer or corrupt replay tail")
        return _ReplayFacts(
            header_hash, tuple(tick_hashes), footer["status"], footer["ticks"], footer["fingerprint"]
        )


def _replay_facts(run: _Run) -> _ReplayFacts | None:
    """Cache both valid facts and read failures for the lifetime of this run."""
    if not run.replay_checked:
        run.replay_checked = True
        if run.replay_path is not None:
            try:
                run.replay_facts = _read_replay_facts(run)
            except (OSError, EOFError, ValueError, RecursionError, zlib.error):
                pass
    return run.replay_facts


def _shared_prefix_matches(first: _ReplayFacts, second: _ReplayFacts) -> bool:
    shared = min(first.footer_ticks, second.footer_ticks)
    return first.header_hash == second.header_hash and (
        shared == 0 or first.tick_hashes[shared - 1] == second.tick_hashes[shared - 1]
    )


def _timed_out(run: _Run) -> bool:
    return run.episode.status == "CONTROLLER_TIMEOUT" or getattr(run.episode, "timed_out", False)


def _runs_agree(first: _Run, second: _Run) -> bool:
    """Timeouts truncate decision comparison to the common completed prefix."""
    if not (_timed_out(first) or _timed_out(second)):
        return (first.episode.status, first.episode.summary.get("fingerprint")) == (
            second.episode.status,
            second.episode.summary.get("fingerprint"),
        )
    if first.replay_path is None or second.replay_path is None:
        return (
            first.replay_path is None
            and second.replay_path is None
            and first.episode.status == second.episode.status
        )
    before, after = _replay_facts(first), _replay_facts(second)
    if before is None or after is None:
        return False
    for timeout_run, failed_run, timeout, failed in (
        (first, second, before, after), (second, first, after, before)
    ):
        if (
            _timed_out(timeout_run)
            and not _timed_out(failed_run)
            and failed.footer_status in {"CONTROLLER_CRASH", "PROTOCOL_ERROR", "RESOURCE_LIMIT"}
            and timeout.footer_ticks > failed.footer_ticks
        ):
            return False
    return _shared_prefix_matches(before, after)


def _comparison_runs(job: _ScenarioJob) -> list[_Run]:
    """The admitted evidence shared by coverage reporting and pair comparison."""
    return [
        run for run in job.runs
        if not run.confirmed_timing and not _is_infra(run) and run.episode.error_code not in SUBMISSION_BUDGET_CODES
    ]


def _fingerprints_differ(job: _ScenarioJob) -> bool:
    runs = _comparison_runs(job)
    # Prefix agreement is not transitive: a short timeout can agree with two
    # longer runs that differ from each other. Compare every admitted pair.
    return any(not _runs_agree(first, second) for first, second in combinations(runs, 2))


def _status_counts(results: Sequence[dict]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
    return dict(sorted(counts.items()))


def evaluate(
    submission_dir: str | os.PathLike[str] | ImportedSubmission,
    scenario_paths: Iterable[str | os.PathLike[str]],
    out_dir: str | os.PathLike[str],
    *,
    controller_seed_secret: bytes,
    image: str = DEFAULT_IMAGE,
    scorer: Scorer | None = None,
    episode_runner: Runner | None = None,
    limits: dict | None = None,
    workers: int = MAX_WORKERS,
    determinism_sample: int = DETERMINISM_SAMPLE,
    hidden: bool = True,
    submission_wall_ms: int = 120 * 600_000,
    frozen_set: FrozenSet | Mapping[str, str] | str | os.PathLike[str] | None = None,
    disk_budget_bytes: int = DISK_BUDGET_BYTES,
) -> list[dict]:
    """Evaluate a submission on every scenario; returns the final Result per scenario, sorted by id.

    ``out_dir`` must not hold earlier evaluation output (:class:`OutputDirectoryNotFresh`,
    raised before anything is written). ``frozen_set`` (a FrozenSet, an id -> canonical
    sha256 mapping, or a SCENARIO-HASHES.sha256 path) is checked before any container is
    touched. It is checked before the import only when this function does the import
    (``submission_dir`` is a path); a caller that passes an :class:`ImportedSubmission`,
    as the ``cb-eval run`` command does, has imported the submission already.

    Raises :class:`EvaluationOutputError` when the final results or the manifest cannot be
    written. ``disk_budget_bytes`` bounds what the evaluation writes below ``out_dir``.
    """
    if not isinstance(controller_seed_secret, bytes | bytearray) or len(controller_seed_secret) < 16:
        raise ValueError("controller_seed_secret must be at least 16 bytes")
    check_hmac_key(controller_seed_secret, what="controller_seed_secret")  # at most 64 bytes (conveyorbench.rng)
    if submission_wall_ms <= 0:
        raise ValueError("submission_wall_ms must be positive")
    if type(disk_budget_bytes) is not int or disk_budget_bytes <= 0:
        raise ValueError("disk_budget_bytes must be a positive integer")
    if disk_budget_bytes < workers * EPISODE_DISK_BYTES:
        # Otherwise no episode could ever start and every day would be charged to the submission.
        raise ValueError(
            f"disk_budget_bytes must cover one round of episodes ({workers} x {EPISODE_DISK_BYTES} bytes)"
        )
    claim_fresh_output(out_dir)
    if isinstance(frozen_set, Mapping):
        frozen = frozen_set_from(frozen_set)
    else:
        frozen = frozen_set if isinstance(frozen_set, FrozenSet | None) else load_frozen_set(frozen_set)
    jobs = load_jobs(scenario_paths, frozen)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True, mode=0o700)
    out.chmod(0o700)
    imported = (
        submission_dir
        if isinstance(submission_dir, ImportedSubmission)
        else import_submission(submission_dir, out / "import")
    )
    digest = None
    startup_error = None
    if episode_runner is None:
        try:
            reap_stale_containers()
            resolved = _image_available("docker", image)
            if resolved:
                digest = resolved
                image = resolved
            else:
                startup_error = "cannot resolve the controller image to an immutable ID"
        except (OSError, subprocess.SubprocessError) as error:
            startup_error = str(error)  # Do not launch while stale cleanup cannot be verified.
    evaluation = Evaluation(
        imported.path,
        Path(out_dir),
        controller_seed_secret=bytes(controller_seed_secret),
        image=image,
        scorer=scorer or _default_scorer(),
        runner=episode_runner or run_docker_episode,
        limits=limits,
        workers=workers,
        determinism_sample=determinism_sample,
        manifest=imported.manifest,
        hidden=hidden,
        submission_wall_ms=submission_wall_ms,
        image_digest=digest,
        startup_error=startup_error,
        submission_sha256=imported.sha256,
        frozen_set=frozen,
        disk_budget_bytes=disk_budget_bytes,
    )
    return evaluation.evaluate_jobs(jobs)

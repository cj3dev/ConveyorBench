# ConveyorBench controller image (spec 07 sections 3.2-3.3, spec 04 section 2).
#
# Runs sdk.container as PID 1 (no --init), with the untrusted sdk.host child over stdio.
# PID 1 closes protocol stdout, reaps orphans and forwards signals to the host group.
# It exits with the host so Docker delivers EOF; exit 251 labels PID exhaustion.
# Docker retains OOMKilled after exit until the evaluator explicitly removes it.
# The engine, scenarios and evaluator never run here. The image carries no secrets, no
# scenario files and no network tooling; the evaluator starts it with --network none,
# a read-only rootfs, dropped capabilities and cgroup limits (cb_eval/docker_episode.py).
#
# Base pinned by digest (python:3.12-slim, pulled 2026-10-22):
FROM python:3.12-slim@sha256:cb33f7f771ecec2ef1225cf39b159591a040391bd73e4c01f00fdfc4c47611d2

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONHASHSEED=0 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/opt/conveyorbench

# Third-party packages allowed to controllers: exact versions, hash-verified.
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-deps --require-hashes -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt \
    && find /usr/local/lib/python3.12 -depth -name __pycache__ -type d -exec rm -rf {} + \
    && rm -rf /root/.cache

# The public conveyorbench package: engine, scenarios, SDK and their shared modules only
# (no tests, runner, CLI or evaluator). Staged by build.sh.
COPY --chown=0:0 conveyorbench /opt/conveyorbench/conveyorbench
RUN chmod -R a+rX,go-w /opt/conveyorbench

USER 65534:65534
WORKDIR /
ENTRYPOINT []
CMD ["python", "-m", "conveyorbench.sdk.host", "--help"]

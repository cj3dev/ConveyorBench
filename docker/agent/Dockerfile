# ConveyorBench agent image (spec 06 §3.3, spec 07 §3.3-3.4): the sealed attempt sandbox.
#
# Contents: Debian stable + Python 3.12 (base pinned by digest), the public dev kit (`cb`:
# engine, generator, SDK, CLI, official scorer) with hash-pinned numpy/networkx, git, the
# /work template (task pack) at /opt/cb/work-template, the trusted PID 1 supervisor/relay,
# the scripted fake agent, and the pinned native CLIs (Track B) from an npm lockfile with
# integrity hashes. No credentials, no hidden data, no evaluator, no network tooling.
# The runner starts it with --network none, read-only rootfs, dropped capabilities,
# tmpfs /work, /home/agent and /tmp, uid 1000, and one mounted gateway socket (read-only dir).
#
# Base pinned by digest (python:3.12-slim, same digest as docker/controller-py312):
FROM python:3.12-slim@sha256:cb33f7f771ecec2ef1225cf39b159591a040391bd73e4c01f00fdfc4c47611d2

ARG NODE_VERSION=22.23.4
ARG NODE_SHA256=1805bcd35e6815559bd2eb97db438d3fdb0eb3a5e6a977b7c1badca76337e9ce
ARG TASK_PACK_SHA256=unknown
ARG REPO_COMMIT=unknown
ARG WORKTREE_DIRTY=unknown

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/opt/cb/lib \
    LANG=C.UTF-8 \
    PATH=/opt/cb/cli/node_modules/.bin:/opt/node/bin:/usr/local/bin:/usr/bin:/bin

RUN apt-get update \
    && apt-get install -y --no-install-recommends git xz-utils \
    && rm -rf /var/lib/apt/lists/*

# Node.js from the official tarball, checksum-pinned (BuildKit verifies before use).
ADD --checksum=sha256:${NODE_SHA256} \
    https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz /tmp/node.tar.xz
RUN mkdir -p /opt/node \
    && tar -xJf /tmp/node.tar.xz -C /opt/node --strip-components=1 \
    && rm -f /tmp/node.tar.xz /opt/node/CHANGELOG.md /opt/node/README.md

# Third-party packages allowed to controllers: exact versions, hash-verified.
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir --no-deps --require-hashes -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt \
    && find /usr/local/lib/python3.12 -depth -name __pycache__ -type d -exec rm -rf {} + \
    && rm -rf /root/.cache

# Native CLIs, pinned by lockfile integrity hashes. Lifecycle scripts are not run by npm;
# the one documented postinstall (copying the platform binary over the wrapper's placeholder,
# inside node_modules) is invoked explicitly so the step is visible and reviewable.
COPY cli/package.json cli/package-lock.json /opt/cb/cli/
RUN cd /opt/cb/cli \
    && npm ci --omit=dev --ignore-scripts --no-audit --no-fund \
    && node node_modules/@anthropic-ai/claude-code/install.cjs \
    && npm cache clean --force \
    && rm -rf /root/.npm /tmp/* \
    && claude --version \
    && codex --version

# The public dev kit (conveyorbench + cb_validator), the task pack template and the trusted
# container-side scripts. Everything root-owned and world-readable; nothing writable.
COPY --chown=0:0 lib /opt/cb/lib
COPY --chown=0:0 work-template /opt/cb/work-template
COPY --chown=0:0 bin /opt/cb/bin
RUN chmod -R a+rX,go-w /opt/cb \
    && find /opt/cb -depth -name __pycache__ -type d -exec rm -rf {} + \
    && echo /opt/cb/lib > /usr/local/lib/python3.12/site-packages/conveyorbench-devkit.pth \
    && ln -s /opt/cb/bin/cb /usr/local/bin/cb \
    && chmod 0755 /opt/cb/bin/cb /opt/cb/bin/cb-fake-agent.py /opt/cb/bin/cb-attempt-init.py \
    && printf 'agent:x:1000:\n' >> /etc/group \
    && printf 'agent:x:1000:1000:agent:/home/agent:/bin/bash\n' >> /etc/passwd \
    && cb --help >/dev/null \
    && env -i /usr/local/bin/python3 -I -c "import numpy, networkx, conveyorbench, cb_validator"

LABEL org.conveyorbench.image="agent" \
      org.conveyorbench.task_pack_sha256="${TASK_PACK_SHA256}" \
      org.conveyorbench.repo_commit="${REPO_COMMIT}" \
      org.conveyorbench.worktree_dirty="${WORKTREE_DIRTY}" \
      org.conveyorbench.node_version="${NODE_VERSION}" \
      org.conveyorbench.claude_code="2.1.310" \
      org.conveyorbench.codex_cli="0.165.0"

USER 1000:1000
WORKDIR /work
ENTRYPOINT []
CMD ["python3", "-P", "-s", "/opt/cb/bin/cb-attempt-init.py"]

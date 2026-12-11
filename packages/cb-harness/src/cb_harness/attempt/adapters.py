"""Harness adapters: the exact command line and environment names a harness runs with inside
the container. Only inference traffic can leave (through the relay to the gateway); product
web tools are additionally disabled by flag where the product has one, and that is recorded.

Secrets: the attempt token is the only secret value; it is written to a 0600 env file the
runner deletes, never to argv. Nothing here reads provider keys."""

from dataclasses import dataclass, field

RELAY_URL = "http://127.0.0.1:8080"
# Beta flags Claude Code 2.1.310 sends on every Messages request (fake-upstream probe, 2026-10-29).
# None enables a server-side tool or egress; the operator gateway config must allowlist them.
CLAUDE_CODE_BETAS = (
    "claude-code-20250219",
    "interleaved-thinking-2025-05-14",
    "thinking-token-count-2026-05-13",
    "context-management-2025-06-27",
    "mid-conversation-tool-changes-2026-07-01",
    "advanced-tool-use-2025-11-20",
    "effort-2025-11-24",
    "thinking-display-updates-2026-08-18",
)
TOKEN_ENV = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY"}
BASE_URL_ENV = {"anthropic": "ANTHROPIC_BASE_URL", "openai": "OPENAI_BASE_URL"}
COMMON_ENV = {
    "HOME": "/home/agent",
    "LANG": "C.UTF-8",
    "TERM": "dumb",
    "NO_COLOR": "1",
    "CI": "1",
    "CB_DEVLOG": "/work/.cb/devlog.jsonl",
}


@dataclass(frozen=True)
class Launch:
    command_line: list
    env: dict  # names -> values; the token value is substituted by the runner
    secret_names: tuple
    web_tools_disabled_by_flag: bool
    version_command: list | None = None
    binary_path: str | None = None
    notes: tuple = field(default_factory=tuple)
    # Where the per-attempt inputs sit: argv positions and env names, never value equality.
    model_argv: tuple = ()
    prompt_argv: tuple = ()
    model_env: tuple = ()


def harness_config_identity(launch):
    """The harness configuration that ran, with the two per-attempt inputs normalised by position.

    The prompt argv slot becomes `{PROMPT}` (bound separately by `prompt.sha256`) and the model
    selector slots become `{MODEL}` (the requested/configured models are bound separately in
    `config` and `gateway`), so one fixed harness configuration hashes the same across the
    models it is run with. Only the adapter-declared positions are replaced: an option whose
    value happens to equal the model text is kept. The token value never appears here. This is a
    hash of the harness invocation, nothing more: a native CLI run with several models is still
    that CLI, not a neutral harness.
    """
    command = list(launch.command_line)
    for index in launch.model_argv:
        command[index] = "{MODEL}"
    for index in launch.prompt_argv:
        command[index] = "{PROMPT}"
    env = {k: v for k, v in launch.env.items() if k not in launch.secret_names}
    for name in launch.model_env:
        if name in env:
            env[name] = "{MODEL}"
    return {"command_line": command, "env": env}


def fake_agent(model, api_style, prompt, options):
    env = {
        **COMMON_ENV,
        BASE_URL_ENV[api_style]: RELAY_URL,
        TOKEN_ENV[api_style]: "{TOKEN}",
        "CB_FAKE_AGENT_MODE": options.get("mode", "submit"),
        "CB_FAKE_AGENT_STYLE": api_style,
        "CB_FAKE_AGENT_MODEL": model,
    }
    return Launch(
        ["python3", "-P", "-s", "/opt/cb/bin/cb-fake-agent.py", prompt],
        env,
        (TOKEN_ENV[api_style],),
        True,
        ["python3", "-P", "-s", "-c", "print('fake-agent/0.1')"],
        "/opt/cb/bin/cb-fake-agent.py",
        prompt_argv=(4,),
        model_env=("CB_FAKE_AGENT_MODEL",),
    )


def claude_code(model, api_style, prompt, options):
    if api_style != "anthropic":
        raise ValueError("claude-code needs an anthropic-style upstream")
    env = {
        **COMMON_ENV,
        "ANTHROPIC_BASE_URL": RELAY_URL,
        "ANTHROPIC_API_KEY": "{TOKEN}",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_ERROR_REPORTING": "1",
        "DISABLE_BUG_COMMAND": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_COST_WARNINGS": "1",
    }
    command = [
        "claude",
        "-p",
        prompt,
        "--model",
        model,
        "--dangerously-skip-permissions",
        "--disallowedTools",
        "WebSearch,WebFetch",
        "--output-format",
        "stream-json",
        "--verbose",
    ]
    if options.get("max_turns"):
        command += ["--max-turns", str(int(options["max_turns"]))]
    return Launch(
        command,
        env,
        ("ANTHROPIC_API_KEY",),
        True,
        ["claude", "--version"],
        "/opt/cb/cli/node_modules/@anthropic-ai/claude-code-linux-x64/claude",
        ("no instruction files: CLAUDE.md is not provided (spec 06 §3.2)",),
        model_argv=(4,),
        prompt_argv=(2,),
    )


def codex_cli(model, api_style, prompt, options):
    if api_style != "openai":
        raise ValueError("codex-cli needs an openai-style (responses) upstream")
    env = {
        **COMMON_ENV,
        "OPENAI_BASE_URL": RELAY_URL + "/v1",
        "OPENAI_API_KEY": "{TOKEN}",
    }
    command = [
        "codex",
        "exec",
        "--skip-git-repo-check",
        "--dangerously-bypass-approvals-and-sandbox",
        "--json",
        "-m",
        model,
        "-c",
        'model_provider="cb"',
        "-c",
        'model_providers.cb.name="ConveyorBench gateway"',
        "-c",
        f'model_providers.cb.base_url="{RELAY_URL}/v1"',
        "-c",
        'model_providers.cb.env_key="OPENAI_API_KEY"',
        "-c",
        'model_providers.cb.wire_api="responses"',
        "-c",
        'web_search="disabled"',
        "-c",
        "analytics.enabled=false",
        prompt,
    ]
    return Launch(
        command,
        env,
        ("OPENAI_API_KEY",),
        True,
        ["codex", "--version"],
        "/opt/cb/cli/node_modules/@openai/codex-linux-x64/vendor/x86_64-unknown-linux-musl/bin/codex",
        ('web_search="disabled" is a config key; the gateway rejects server-side tools regardless',),
        model_argv=(6,),
        prompt_argv=(len(command) - 1,),
    )


def opencode(model, api_style, prompt, options):
    raise ValueError("opencode is not installed in the agent image (no pinned npm release matched)")


ADAPTERS = {
    "fake-agent": fake_agent,
    "claude-code": claude_code,
    "codex-cli": codex_cli,
    "opencode": opencode,
}


def launch_for(harness, model, api_style, prompt, options=None):
    try:
        adapter = ADAPTERS[harness]
    except KeyError:
        raise ValueError(f"unknown harness: {harness}") from None
    launch = adapter(model, api_style, prompt, dict(options or {}))
    for name, value in launch.env.items():
        if "\n" in name or "\n" in value or "=" in name:
            raise ValueError("environment entries must be single-line NAME=value")
    return launch

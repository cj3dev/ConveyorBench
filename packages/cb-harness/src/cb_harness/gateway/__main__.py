"""Foreground-only operator CLI. Only mint writes an attempt token to stdout."""

import argparse
import ipaddress
import json
import sys
from pathlib import Path

from .config import load_config
from .server import SETTLE_SECONDS, GatewayServer
from .telemetry import Telemetry, summarize
from .tokens import CorruptLedger, TokenRegistry


def listen_address(value, allow_all):
    if value.startswith("unix:"):
        path = value[5:]
        if not path.startswith("/") or len(path.encode()) > 100 or "\0" in path:
            raise ValueError("unix listen path must be absolute and shorter than 100 bytes")
        return "unix", path
    try:
        host, port = value.rsplit(":", 1)
        host = host.strip("[]")
        address = ipaddress.ip_address(host)
        port = int(port)
        if not 0 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise ValueError("listen must be an IP literal and port") from None
    if not address.is_loopback and not allow_all:
        raise ValueError("non-loopback binding requires --allow-all-interfaces")
    if address.version == 6 and host != "::1":
        raise ValueError("only loopback IPv6 listening is supported in V0.1")
    return host, port


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m cb_harness.gateway")
    sub = parser.add_subparsers(dest="command", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--config", required=True)
    serve.add_argument("--tokens", required=True)
    serve.add_argument("--log-dir", required=True)
    serve.add_argument("--listen", default="127.0.0.1:8080", help="IP:port, or unix:/absolute/path")
    serve.add_argument("--allow-all-interfaces", action="store_true")
    serve.add_argument(
        "--drain-timeout",
        type=int,
        default=30,
        help="seconds to let in-flight requests finish at shutdown before cancelling them",
    )
    serve.add_argument(
        "--settle-timeout",
        type=int,
        default=SETTLE_SECONDS,
        help="seconds to let cancelled requests unwind before the drain finalises them itself",
    )
    mint = sub.add_parser("mint")
    mint.add_argument("--config", required=True)
    mint.add_argument("--tokens", required=True)
    mint.add_argument("--attempt-id", required=True)
    mint.add_argument("--upstream", required=True)
    mint.add_argument("--models", nargs="+", required=True)
    mint.add_argument("--spend-cap-micro-usd", type=int, required=True)
    mint.add_argument("--expires-at", type=int, required=True, help="UTC epoch seconds")
    mint.add_argument("--requests-per-minute", type=int, default=60)
    mint.add_argument("--burst", type=int, default=10)
    mint.add_argument("--max-concurrent", type=int, default=2)
    mint.add_argument("--max-output-tokens", type=int, default=4096)
    revoke = sub.add_parser("revoke", help="tombstone an attempt's token; spend and identity stay")
    revoke.add_argument("--tokens", required=True)
    revoke.add_argument("--attempt-id", required=True)
    summary = sub.add_parser("summarize")
    summary.add_argument("log")
    summary.add_argument("--attempt-ends", help="JSON object mapping attempt ids to UTC epoch milliseconds")
    summary.add_argument("--max-provider-wait-ms", type=int, default=60_000)
    summary.add_argument("--ledger", help="durable token ledger to reconcile with logged costs")
    args = parser.parse_args(argv)
    try:
        if args.command == "summarize":
            ends = json.loads(Path(args.attempt_ends).read_text()) if args.attempt_ends else None
            print(
                json.dumps(
                    summarize(
                        args.log,
                        attempt_ends=ends,
                        max_provider_wait_ms=args.max_provider_wait_ms,
                        ledger=args.ledger,
                    ),
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
            return 0
        if args.command == "revoke":
            return 0 if TokenRegistry(args.tokens).revoke(args.attempt_id) else 1
        config = load_config(args.config)
        registry = TokenRegistry(args.tokens)
        if args.command == "mint":
            upstream = config.upstreams.get(args.upstream)
            if upstream is None or not set(args.models) <= upstream.models.keys():
                raise ValueError("unknown upstream or model")
            token = registry.mint(
                args.attempt_id,
                args.upstream,
                args.models,
                args.spend_cap_micro_usd,
                args.expires_at,
                {
                    "requests_per_minute": args.requests_per_minute,
                    "burst": args.burst,
                    "max_concurrent": args.max_concurrent,
                },
                max_output_tokens=args.max_output_tokens,
            )
            print(token)
            return 0
        address = listen_address(args.listen, args.allow_all_interfaces)
        telemetry = Telemetry(
            args.log_dir,
            secrets=[u.key for u in config.upstreams.values()],
            max_bytes=config.max_log_bytes,
            denial_burst=config.denial_log_burst,
            denial_interval=config.denial_log_interval,
        )
        if not 0 <= args.drain_timeout <= 3600 or not 0 <= args.settle_timeout <= 3600:
            raise ValueError("drain or settle timeout out of range")
        with GatewayServer(address, config, registry, telemetry) as server:
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            cancelled, forced = server.drain(args.drain_timeout, settle=args.settle_timeout)
            # The only non-token stdout line: lets an operator reconcile terminal rows.
            print(f"cb-gateway: drained cancelled={cancelled} forced={forced}", flush=True)
        return 0
    except CorruptLedger:
        print("cb-gateway: corrupt token ledger; restore a verified ledger before starting", file=sys.stderr)
        return 2
    except (ValueError, OSError, KeyError, TypeError):
        # Never render configuration, OS errors, URLs or exception messages containing secrets.
        print("cb-gateway: invalid configuration, registry, or input; check operator files", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

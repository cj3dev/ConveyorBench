"""A zero-spend fake provider speaking the real Anthropic Messages and OpenAI Responses/Chat
wire protocols (JSON and SSE), for smoke tests and native-CLI dry runs through the gateway.

It requires the real upstream credential the gateway injects (so a forwarded attempt token
would be rejected), reports usage and a model id, and echoes the credential inside its text so
the gateway's scrubbing can be asserted end to end. Behaviour switches (status, overload,
retry-after, reply text) are plain server attributes."""

import contextlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DEFAULT_KEY = "fake-upstream-secret-key-0000"
DEFAULT_REPLY = "I have read the task. The submission is in place. Done."


class FakeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def handle(self):
        # A peer that resets (the gateway's own cuts) is not an error worth a traceback.
        with contextlib.suppress(ConnectionResetError, BrokenPipeError):
            super().handle()

    def _send(self, status, body, headers=()):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            self.wfile.write(data)

    def _sse(self, events):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            for name, payload in events:
                frame = b""
                if name:
                    frame += b"event: " + name.encode() + b"\n"
                frame += b"data: " + json.dumps(payload).encode() + b"\n\n"
                self.wfile.write(frame)
                self.wfile.flush()
                if self.server.stream_delay_s:
                    time.sleep(self.server.stream_delay_s)
        except (BrokenPipeError, ConnectionResetError):
            pass
        self.close_connection = True

    def do_GET(self):
        self._send(404, {"error": {"message": "not found", "type": "not_found_error"}})

    def do_POST(self):
        server = self.server
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {"_invalid": True}
        presented = self.headers.get("x-api-key") or self.headers.get("Authorization", "")
        presented = presented.removeprefix("Bearer ")
        with server.lock:
            server.requests.append(
                {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                    "utc_ms": int(time.time() * 1000),
                }
            )
            index = len(server.requests)
        if presented != server.key:
            self._send(
                401, {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}}
            )
            return
        if server.status != 200:
            headers = [("Retry-After", str(server.retry_after))] if server.retry_after is not None else []
            if server.status == 529:
                payload = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}
            elif server.status == 429:
                payload = {"type": "error", "error": {"type": "rate_limit_error", "message": "slow down"}}
            else:
                payload = {"type": "error", "error": {"type": "api_error", "message": "unavailable"}}
            self._send(server.status, payload, headers)
            return
        reply = server.reply_for(index, body)
        model = body.get("model", "fake-model")
        usage_in, usage_out = server.usage
        stream = body.get("stream") is True
        path = self.path.split("?", 1)[0]
        if path.endswith("/v1/messages/count_tokens"):
            self._send(200, {"input_tokens": usage_in})
        elif path.endswith("/v1/messages"):
            if stream:
                self._sse(anthropic_stream(model, reply, usage_in, usage_out, index))
            else:
                self._send(200, anthropic_message(model, reply, usage_in, usage_out, index))
        elif path.endswith("/v1/responses"):
            if stream:
                self._sse(responses_stream(model, reply, usage_in, usage_out, index))
            else:
                self._send(200, responses_object(model, reply, usage_in, usage_out, index))
        elif path.endswith("/v1/chat/completions"):
            if stream:
                self._sse(chat_stream(model, reply, usage_in, usage_out, index))
            else:
                self._send(200, chat_object(model, reply, usage_in, usage_out, index))
        else:
            self._send(404, {"error": {"message": "unknown route", "type": "not_found_error"}})


def anthropic_message(model, text, usage_in, usage_out, index):
    return {
        "id": f"msg_fake_{index:06d}",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": usage_in, "output_tokens": usage_out},
    }


def anthropic_stream(model, text, usage_in, usage_out, index):
    message = anthropic_message(model, "", usage_in, 1, index)
    message["content"] = []
    message["stop_reason"] = None
    half = max(1, len(text) // 2)
    return [
        ("message_start", {"type": "message_start", "message": message}),
        (
            "content_block_start",
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        ),
        (
            "content_block_delta",
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text[:half]}},
        ),
        (
            "content_block_delta",
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text[half:]}},
        ),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        (
            "message_delta",
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": usage_out},
            },
        ),
        ("message_stop", {"type": "message_stop"}),
    ]


def responses_object(model, text, usage_in, usage_out, index):
    return {
        "id": f"resp_fake_{index:06d}",
        "object": "response",
        "created_at": 1_700_000_000,
        "status": "completed",
        "model": model,
        "output": [
            {
                "type": "message",
                "id": f"msg_fake_{index:06d}",
                "status": "completed",
                "role": "assistant",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        ],
        "usage": {
            "input_tokens": usage_in,
            "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": usage_out,
            "output_tokens_details": {"reasoning_tokens": 0},
            "total_tokens": usage_in + usage_out,
        },
    }


def responses_stream(model, text, usage_in, usage_out, index):
    final = responses_object(model, text, usage_in, usage_out, index)
    created = dict(final, status="in_progress", output=[], usage=None)
    item = final["output"][0]
    events = [
        ("response.created", {"type": "response.created", "sequence_number": 0, "response": created}),
        (
            "response.output_item.added",
            {
                "type": "response.output_item.added",
                "sequence_number": 1,
                "output_index": 0,
                "item": dict(item, status="in_progress", content=[]),
            },
        ),
        (
            "response.content_part.added",
            {
                "type": "response.content_part.added",
                "sequence_number": 2,
                "item_id": item["id"],
                "output_index": 0,
                "content_index": 0,
                "part": {"type": "output_text", "text": "", "annotations": []},
            },
        ),
        (
            "response.output_text.delta",
            {
                "type": "response.output_text.delta",
                "sequence_number": 3,
                "item_id": item["id"],
                "output_index": 0,
                "content_index": 0,
                "delta": text,
            },
        ),
        (
            "response.output_text.done",
            {
                "type": "response.output_text.done",
                "sequence_number": 4,
                "item_id": item["id"],
                "output_index": 0,
                "content_index": 0,
                "text": text,
            },
        ),
        (
            "response.content_part.done",
            {
                "type": "response.content_part.done",
                "sequence_number": 5,
                "item_id": item["id"],
                "output_index": 0,
                "content_index": 0,
                "part": item["content"][0],
            },
        ),
        (
            "response.output_item.done",
            {"type": "response.output_item.done", "sequence_number": 6, "output_index": 0, "item": item},
        ),
        ("response.completed", {"type": "response.completed", "sequence_number": 7, "response": final}),
    ]
    return events


def chat_object(model, text, usage_in, usage_out, index):
    return {
        "id": f"chatcmpl_fake_{index:06d}",
        "object": "chat.completion",
        "created": 1_700_000_000,
        "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": usage_in,
            "completion_tokens": usage_out,
            "total_tokens": usage_in + usage_out,
        },
    }


def chat_stream(model, text, usage_in, usage_out, index):
    base = {
        "id": f"chatcmpl_fake_{index:06d}",
        "object": "chat.completion.chunk",
        "created": 1_700_000_000,
        "model": model,
    }
    return [
        (
            None,
            dict(
                base,
                choices=[
                    {"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}
                ],
            ),
        ),
        (None, dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])),
        (
            None,
            dict(
                base,
                choices=[],
                usage={
                    "prompt_tokens": usage_in,
                    "completion_tokens": usage_out,
                    "total_tokens": usage_in + usage_out,
                },
            ),
        ),
        (None, "[DONE]"),
    ]


class FakeUpstream(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address=("127.0.0.1", 0), *, key=DEFAULT_KEY, reply=None, echo_key=True):
        super().__init__(address, FakeHandler)
        self.key = key
        self.reply = reply or DEFAULT_REPLY
        self.echo_key = echo_key
        self.status = 200
        self.retry_after = None
        self.usage = (12, 7)
        self.stream_delay_s = 0
        self.requests = []
        self.lock = threading.Lock()
        self.replies = {}  # request index -> text, for scripted sequences

    def reply_for(self, index, body):
        text = self.replies.get(index, self.reply)
        if self.echo_key:
            text = f"{text} (upstream credential echo: {self.key})"
        return text

    @property
    def base_url(self):
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"


@contextlib.contextmanager
def serve_fake_upstream(**options):
    server = FakeUpstream(**options)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def gateway_config_toml(
    base_url,
    *,
    style="anthropic",
    key_env="CB_FAKE_UPSTREAM_KEY",
    priced=True,
    public_model="fake-model",
    upstream_model="fake-model-2026-10",
    betas=(),
):
    """Operator TOML for one fake upstream. The credential stays in the environment."""
    settings = ""
    if betas:
        settings = "[gateway]\nbeta_allowlist = [" + ", ".join(f'"{b}"' for b in betas) + "]\n"
    pricing = ""
    if priced:
        pricing = (
            f'[upstreams.fake.pricing."{upstream_model}"]\n'
            "input = 3000000\noutput = 15000000\ncache_read = 300000\ncache_write = 3750000\n"
            "max_input_tokens = 200000\n"
        )
    return (
        settings + "[upstreams.fake]\n"
        f'api_style = "{style}"\n'
        f'base_url = "{base_url}"\n'
        "allow_insecure_http = true\n"
        f'key_env = "{key_env}"\n'
        f'provider = "{"anthropic" if style == "anthropic" else "openai"}"\n'
        f'[upstreams.fake.models]\n"{public_model}" = "{upstream_model}"\n' + pricing
    )


def main(argv=None):
    import argparse
    import signal

    parser = argparse.ArgumentParser(prog="python -m cb_harness.attempt.fake_upstream")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--key-env", default="CB_FAKE_UPSTREAM_KEY")
    args = parser.parse_args(argv)
    import os

    key = os.environ.get(args.key_env) or DEFAULT_KEY
    server = FakeUpstream(("127.0.0.1", args.port), key=key)
    print(server.base_url, flush=True)
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt))
    with contextlib.suppress(KeyboardInterrupt):
        server.serve_forever()
    server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

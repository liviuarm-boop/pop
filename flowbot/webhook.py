"""Webhook receiver for TradingView alerts.

Two layers, split on purpose. `SignalRouter` holds all the logic and knows
nothing about HTTP, so every rule below is testable without opening a socket.
The HTTP layer around it is stdlib only -- a webhook receiver takes one JSON
POST and answers with a status code, and pulling in a web framework for that
would add a dependency to the project without adding a capability.

The three defences here exist because a webhook URL is an unauthenticated door
onto the public internet, and TradingView's own delivery is at-least-once:

  * a shared token, compared in constant time. This is a bearer token, not a
    signature -- Pine cannot compute an HMAC -- so it is only worth anything
    over HTTPS, and it is the weakest of the three.
  * freshness, because a captured payload replayed tomorrow is still perfectly
    valid JSON with a perfectly valid token.
  * idempotency on the signal id, because the same alert genuinely does arrive
    twice, and the failure mode is opening the position twice.

Run it behind a reverse proxy that terminates TLS. `http.server` is not a
hardened front door and is not pretending to be one.
"""

from __future__ import annotations

import hmac
import json
import logging
import os
import time
from collections import OrderedDict
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from flowbot.executor import Executor, Fill, PaperExecutor
from flowbot.gate import AccountState, GateConfig, evaluate
from flowbot.schema import Signal, SignalError, parse_signal
from flowbot.sizing import SizingConfig
from flowbot.venue import BinanceUsdMPublic, VenueError, venue_symbol

log = logging.getLogger("flowbot.webhook")

MAX_BODY_BYTES = 16_384


@dataclass(frozen=True)
class RouterConfig:
    token: str = ""
    # TradingView stamps `t` with the bar's OPEN time, so an alert on a closed
    # 1m bar is already 60s old when it is sent, and a 15m bar is 900s old. The
    # default accommodates the timeframes this system is meant for; raise it if
    # you run the indicator on something slower.
    max_signal_age_seconds: float = 1800.0
    seen_ids_capacity: int = 4096


class SignalRouter:
    """Everything that happens to a payload, minus the HTTP."""

    def __init__(
        self,
        client: BinanceUsdMPublic,
        account: AccountState,
        executor: Executor | None = None,
        config: RouterConfig | None = None,
        gate_config: GateConfig | None = None,
        sizing_config: SizingConfig | None = None,
    ) -> None:
        self.client = client
        self.account = account
        self.executor = executor or PaperExecutor()
        self.config = config or RouterConfig()
        self.gate_config = gate_config or GateConfig()
        self.sizing_config = sizing_config
        self._seen: OrderedDict[str, float] = OrderedDict()

    # -- defences ---------------------------------------------------------
    def _token_ok(self, signal: Signal) -> bool:
        expected = self.config.token
        if not expected:
            # No token configured means the operator opted out. Say so loudly
            # rather than silently accepting anything that arrives.
            log.warning("no webhook token configured; accepting unauthenticated payloads")
            return True
        return hmac.compare_digest(expected, signal.token)

    def _already_seen(self, signal_id: str) -> bool:
        return signal_id in self._seen

    def _record_seen(self, signal_id: str, now: float) -> None:
        """Mark a signal handled.

        Deliberately separate from the membership test, and deliberately called
        only once a decision exists. Recording on the way in would mark a signal
        seen even when the venue was unreachable and we returned 503 -- and 503
        is exactly the status that invites a retry. The retry would then be
        answered "duplicate", and a signal nobody ever evaluated would be
        dropped for good.
        """
        self._seen[signal_id] = now
        while len(self._seen) > self.config.seen_ids_capacity:
            self._seen.popitem(last=False)

    # -- main path --------------------------------------------------------
    def handle(self, body: bytes, now: float | None = None) -> tuple[int, dict]:
        """Process one raw request body.

        Returns:
            (http_status, response_body). A rejected signal is not an HTTP
            error -- the request was well formed and the answer is "no" -- so
            only malformed input and genuine faults get 4xx/5xx.
        """
        now = time.time() if now is None else now

        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return 400, {"ok": False, "error": f"malformed body: {exc}"}

        try:
            signal = parse_signal(payload)
        except SignalError as exc:
            log.warning("rejected payload: %s", exc)
            return 400, {"ok": False, "error": str(exc)}

        if not self._token_ok(signal):
            log.warning("bad token on signal %s", signal.id)
            return 401, {"ok": False, "error": "bad token"}

        age = now - signal.bar_time_ms / 1000.0
        if age > self.config.max_signal_age_seconds:
            return 409, {
                "ok": False,
                "error": f"signal is {age:.0f}s old",
                "signal_id": signal.id,
            }
        if age < -60.0:
            # Clock skew is one thing; a bar timestamped in the future is another.
            return 409, {"ok": False, "error": "signal timestamped in the future"}

        if self._already_seen(signal.id):
            log.info("duplicate delivery of %s ignored", signal.id)
            return 200, {"ok": True, "duplicate": True, "signal_id": signal.id}

        try:
            snapshot = self.client.snapshot(venue_symbol(signal.symbol))
        except VenueError as exc:
            log.error("venue unavailable for %s: %s", signal.symbol, exc)
            return 503, {"ok": False, "error": str(exc), "signal_id": signal.id}

        decision = evaluate(
            signal,
            snapshot,
            self.account,
            config=self.gate_config,
            sizing_config=self.sizing_config,
            now=now,
        )

        if decision.accept and decision.sizing is not None and decision.cost is not None:
            fill = Fill(
                signal_id=signal.id,
                symbol=snapshot.symbol,
                side=signal.side,
                qty=decision.sizing.qty,
                entry=signal.entry,
                stop=signal.stop,
                tp1=signal.tp1,
                tp2=signal.tp2,
                notional_usd=decision.sizing.notional_usd,
                leverage=decision.sizing.leverage,
                breakedge_bps=decision.cost.total_bps,
                net_bps=decision.live_net_bps or 0.0,
            )
            self.executor.submit(signal, decision.sizing, fill)
            log.info("accepted %s: %s", signal.id, decision.as_row())
        else:
            log.info("declined %s: %s", signal.id, decision.reason)

        # Only now: the signal has been evaluated and its outcome is final.
        self._record_seen(signal.id, now)
        return 200, {"ok": True, **decision.as_row()}


def make_handler(router: SignalRouter):
    class Handler(BaseHTTPRequestHandler):
        server_version = "flowbot/0.1"

        def _respond(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            if self.path.rstrip("/") not in ("/tv", ""):
                self._respond(404, {"ok": False, "error": "unknown path"})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._respond(400, {"ok": False, "error": "bad Content-Length"})
                return
            if length <= 0 or length > MAX_BODY_BYTES:
                self._respond(413, {"ok": False, "error": "body size out of range"})
                return
            status, payload = router.handle(self.rfile.read(length))
            self._respond(status, payload)

        def do_GET(self) -> None:
            self._respond(200, {"ok": True, "service": "flowbot", "accepts": "POST /tv"})

        def log_message(self, fmt: str, *args) -> None:
            log.debug("%s - %s", self.address_string(), fmt % args)

    return Handler


def main() -> int:
    logging.basicConfig(
        level=os.environ.get("FLOWBOT_LOG", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    host = os.environ.get("FLOWBOT_HOST", "127.0.0.1")
    port = int(os.environ.get("FLOWBOT_PORT", "8787"))
    equity = float(os.environ.get("FLOWBOT_EQUITY_USD", "1000"))
    token = os.environ.get("FLOWBOT_TOKEN", "")

    router = SignalRouter(
        client=BinanceUsdMPublic(),
        account=AccountState(equity_usd=equity),
        executor=PaperExecutor(),
        config=RouterConfig(token=token),
    )

    server = ThreadingHTTPServer((host, port), make_handler(router))
    log.info("listening on http://%s:%d/tv  (paper executor, equity $%.0f)", host, port, equity)
    if not token:
        log.warning("FLOWBOT_TOKEN is unset — anyone who finds this URL can post to it")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log.info("shutting down")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

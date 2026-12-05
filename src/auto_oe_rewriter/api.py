"""Pure-stdlib ThreadingHTTPServer API and dispatch router for auto_oe_rewriter."""

from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from auto_oe_rewriter.cli import OeRewriterRuntime
from auto_oe_rewriter.dict_epoch_gate import EpochOverlapError, EpochValidationError
from auto_oe_rewriter.store_rollout_router import StoreRouteError


ROUTE_SPECS: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Liveness and SQLite WAL status check"},
    {"method": "GET", "path": "/routes", "summary": "List available JSON HTTP endpoints"},
    {"method": "GET", "path": "/api/epochs", "summary": "List lexicon epochs and transitions"},
    {"method": "POST", "path": "/api/epochs/publish", "summary": "Publish/activate a lexicon epoch with overlap guard"},
    {"method": "POST", "path": "/api/epochs/rollback", "summary": "Roll back a canary epoch and evict stale cache"},
    {"method": "POST", "path": "/api/epochs/promote", "summary": "Promote a canary epoch (monotonic rollout percentage only)"},
    {"method": "POST", "path": "/api/rollout/preview", "summary": "Preview deterministic store-to-version rollout assignments"},
    {"method": "POST", "path": "/api/rewrite", "summary": "Compile OE query rewrite tree and persist journal receipt"},
    {"method": "GET", "path": "/api/journal", "summary": "Replay persisted rewrite receipts and health summary"},
    {"method": "POST", "path": "/api/journal/reconcile", "summary": "Reconcile baseline vs canary receipts with explicit coverage gaps"},
)


class OeRewriterApp:
    """Testable HTTP application dispatcher backed by OeRewriterRuntime."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        policy_path: str | Path | None = None,
    ) -> None:
        self.runtime = OeRewriterRuntime(db_path=db_path, policy_path=policy_path)

    def dispatch(
        self,
        method: str,
        raw_path: str,
        payload: dict[str, Any] | None = None,
    ) -> tuple[int, dict[str, Any]]:
        """Pure request dispatcher for both live ThreadingHTTPServer and unit tests."""
        verb = method.strip().upper()
        parsed_url = urlsplit(raw_path)
        path = parsed_url.path.rstrip("/") or "/"
        query_params = parse_qs(parsed_url.query)
        body = payload if isinstance(payload, dict) else {}

        if verb == "GET" and path == "/healthz":
            return int(HTTPStatus.OK), {
                "status": "ok",
                "service": "auto_oe_rewriter",
                "policy_version": self.runtime.policy.get("policy_version", ""),
                "policy_digest": self.runtime.policy.get("_policy_digest", ""),
                "journal_mode": self.runtime.db.journal_mode(),
                "table_counts": self.runtime.db.table_counts(),
            }

        if verb == "GET" and path == "/routes":
            return int(HTTPStatus.OK), {"routes": list(ROUTE_SPECS)}

        if verb == "GET" and path == "/api/epochs":
            brand_scope = query_params.get("brand_scope", [None])[0]
            channel = query_params.get("channel", [None])[0]
            return int(HTTPStatus.OK), {
                "epochs": self.runtime.epoch_gate.list_epochs(brand_scope=brand_scope, channel=channel),
                "transitions": self.runtime.epoch_gate.list_transitions(limit=30),
                "cache_stats": self.runtime.compiler.cache_stats(),
            }

        if verb == "POST" and path == "/api/epochs/publish":
            if "epoch_id" not in body or "brand_scope" not in body or "effective_from" not in body:
                return int(HTTPStatus.BAD_REQUEST), {
                    "error": "INVALID_PAYLOAD",
                    "message": "epoch_id, brand_scope, and effective_from are required",
                }
            activate = bool(body.get("activate", True))
            reason = str(body.get("reason", "api_publish"))
            try:
                published = self.runtime.publish_lexicon(body, activate=activate, reason=reason)
                return int(HTTPStatus.CREATED), {"ok": True, **published}
            except EpochOverlapError as exc:
                return int(HTTPStatus.CONFLICT), {"ok": False, **exc.to_dict()}
            except (EpochValidationError, KeyError, ValueError) as exc:
                return int(HTTPStatus.BAD_REQUEST), {"ok": False, "error": str(exc)}

        if verb == "POST" and path == "/api/epochs/rollback":
            epoch_id = str(body.get("epoch_id", "")).strip()
            if not epoch_id:
                return int(HTTPStatus.BAD_REQUEST), {"ok": False, "error": "epoch_id is required"}
            restore_epoch_id = body.get("restore_epoch_id")
            reason = str(body.get("reason", "api_rollback"))
            try:
                outcome = self.runtime.rollback_lexicon(
                    epoch_id,
                    restore_epoch_id=(str(restore_epoch_id).strip() if restore_epoch_id else None),
                    reason=reason,
                )
                return int(HTTPStatus.OK), {"ok": True, **outcome}
            except EpochOverlapError as exc:
                return int(HTTPStatus.CONFLICT), {"ok": False, **exc.to_dict()}
            except EpochValidationError as exc:
                return int(HTTPStatus.BAD_REQUEST), {"ok": False, "error": str(exc)}

        if verb == "POST" and path == "/api/epochs/promote":
            epoch_id = str(body.get("epoch_id", "")).strip()
            if not epoch_id:
                return int(HTTPStatus.BAD_REQUEST), {"ok": False, "error": "epoch_id is required"}
            raw_pct = body.get("rollout_percent")
            rollout_percent = int(raw_pct) if raw_pct is not None else None
            reason = str(body.get("reason", "api_promote"))
            try:
                record = self.runtime.epoch_gate.promote_epoch(
                    epoch_id,
                    rollout_percent=rollout_percent,
                    reason=reason,
                )
                return int(HTTPStatus.OK), {"ok": True, "epoch": record.to_summary_dict()}
            except EpochOverlapError as exc:
                return int(HTTPStatus.CONFLICT), {"ok": False, **exc.to_dict()}
            except (EpochValidationError, ValueError) as exc:
                return int(HTTPStatus.BAD_REQUEST), {"ok": False, "error": str(exc)}

        if verb == "POST" and path == "/api/rollout/preview":
            store_ids = body.get("store_ids")
            if not isinstance(store_ids, list) or not store_ids:
                return int(HTTPStatus.BAD_REQUEST), {
                    "ok": False,
                    "error": "store_ids must be a non-empty list of repair-store identifiers",
                }
            brand_scope = str(body.get("brand_scope", "VAG"))
            channel = str(body.get("channel", "garage_b2b"))
            as_of = body.get("as_of")
            try:
                routes = self.runtime.preview_route(
                    store_ids=[str(item) for item in store_ids],
                    brand_scope=brand_scope,
                    channel=channel,
                    as_of=(str(as_of) if as_of else None),
                )
                return int(HTTPStatus.OK), {"ok": True, "routes": routes}
            except StoreRouteError as exc:
                return int(HTTPStatus.CONFLICT), {"ok": False, "error": str(exc)}

        if verb == "POST" and path == "/api/rewrite":
            raw_query = body.get("raw_query")
            if not isinstance(raw_query, str):
                return int(HTTPStatus.BAD_REQUEST), {"ok": False, "error": "raw_query string is required"}
            query_id = str(body.get("query_id", "API-Q-001"))
            brand_scope = str(body.get("brand_scope", "VAG"))
            channel = str(body.get("channel", "garage_b2b"))
            as_of = body.get("as_of")
            store_id = body.get("store_id")
            relevant = body.get("relevant_oe_codes") or ()
            extra_logits = body.get("extra_raw_logits")
            try:
                res = self.runtime.rewrite_query(
                    query_id=query_id,
                    raw_query=raw_query,
                    brand_scope=brand_scope,
                    channel=channel,
                    as_of=(str(as_of) if as_of else None),
                    store_id=(str(store_id).strip() if store_id is not None else None),
                    relevant_oe_codes=relevant,
                    extra_raw_logits=extra_logits,
                )
                return int(HTTPStatus.OK), {"ok": True, **res}
            except StoreRouteError as exc:
                return int(HTTPStatus.CONFLICT), {"ok": False, "error": str(exc)}
            except EpochValidationError as exc:
                return int(HTTPStatus.NOT_FOUND), {"ok": False, "error": str(exc)}

        if verb == "GET" and path == "/api/journal":
            epoch_id = query_params.get("epoch_id", [None])[0]
            query_id = query_params.get("query_id", [None])[0]
            limit_raw = query_params.get("limit", ["50"])[0]
            try:
                limit = max(1, min(500, int(limit_raw)))
            except ValueError:
                limit = 50
            return int(HTTPStatus.OK), {
                "summary": self.runtime.journal.health_summary(epoch_id=epoch_id),
                "receipts": self.runtime.journal.replay(epoch_id=epoch_id, query_id=query_id, limit=limit),
            }

        if verb == "POST" and path == "/api/journal/reconcile":
            baseline_id = str(body.get("baseline_epoch_id", "")).strip()
            canary_id = str(body.get("canary_epoch_id", "")).strip()
            if not baseline_id or not canary_id:
                return int(HTTPStatus.BAD_REQUEST), {
                    "ok": False,
                    "error": "baseline_epoch_id and canary_epoch_id are required",
                }
            try:
                min_rate = float(body.get("min_dual_coverage_rate", 0.8))
            except (TypeError, ValueError):
                return int(HTTPStatus.BAD_REQUEST), {"ok": False, "error": "min_dual_coverage_rate must be numeric"}
            report = self.runtime.journal.reconcile(
                baseline_id, canary_id, min_dual_coverage_rate=min_rate
            )
            return int(HTTPStatus.OK), {"ok": True, "reconciliation": report.to_dict()}

        return int(HTTPStatus.NOT_FOUND), {
            "ok": False,
            "error": "ROUTE_NOT_FOUND",
            "method": verb,
            "path": path,
        }

    def close(self) -> None:
        self.runtime.close()


def create_http_server(
    app: OeRewriterApp,
    host: str = "0.0.0.0",
    port: int = 8000,
) -> ThreadingHTTPServer:
    """Build a ThreadingHTTPServer bound to the given OeRewriterApp instance."""

    class _Handler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, body: dict[str, Any]) -> None:
            encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:  # noqa: N802
            status, body = app.dispatch("GET", self.path, None)
            self._send_json(status, body)

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw_bytes = self.rfile.read(length) if length > 0 else b"{}"
            try:
                parsed_body = json.loads(raw_bytes.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                self._send_json(int(HTTPStatus.BAD_REQUEST), {"ok": False, "error": "INVALID_JSON"})
                return
            status, body = app.dispatch("POST", self.path, parsed_body)
            self._send_json(status, body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    return ThreadingHTTPServer((host, port), _Handler)


def main() -> None:
    host = os.environ.get("OE_REWRITER_HOST", "0.0.0.0")
    port = int(os.environ.get("OE_REWRITER_PORT", "8000"))
    db_path = os.environ.get("OE_REWRITER_DB", "./data/oe_rewriter.sqlite3")
    policy_path = os.environ.get("OE_REWRITER_POLICY")
    app = OeRewriterApp(db_path=db_path, policy_path=policy_path)
    server = create_http_server(app, host=host, port=port)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        app.close()


if __name__ == "__main__":
    main()

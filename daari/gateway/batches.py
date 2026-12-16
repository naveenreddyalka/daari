"""OpenAI-compatible Batch API — local sequential drain (#433, #442, #443).

Inline `requests` or `input_file_id` (JSONL via `/v1/files`). Completed jobs
write `output_file_id` / `error_file_id` JSONL when a FileStore is attached.
Jobs persist to SQLite across restarts when `batches.path` is set.
At most one batch job runs at a time so local GPUs are not stampeded.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterable

IMAGE_BATCH_ENDPOINT = "/v1/images/generations"
_IMAGE_URL_TTL_SECONDS = 24 * 3600

from daari.gateway.request_log import log_gateway_event
from daari.observability.batch_webhooks import schedule_batch_completion_webhook
from daari.security.at_rest import AtRestDecryptError, loads_json_maybe_sealed, seal_text

STATUS_VALIDATING = "validating"
STATUS_FAILED = "failed"
STATUS_IN_PROGRESS = "in_progress"
STATUS_COMPLETED = "completed"
STATUS_CANCELLING = "cancelling"
STATUS_CANCELLED = "cancelled"
STATUS_EXPIRED = "expired"

_TERMINAL_STATUSES = frozenset(
    {STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED, STATUS_EXPIRED}
)

ITEM_PENDING = "pending"
ITEM_COMPLETED = "completed"
ITEM_FAILED = "failed"
ITEM_SKIPPED = "skipped"

ExecuteOne = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS batch_jobs (
    id TEXT PRIMARY KEY,
    payload TEXT NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS batch_order (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL UNIQUE
);
"""


class BatchItemRejected(Exception):
    """Per-item rejection with a structured error body (e.g. 402 budget)."""

    def __init__(self, error: dict[str, Any]) -> None:
        self.error = error
        super().__init__(str(error.get("message") or error.get("type") or "rejected"))


@dataclass
class BatchGovernance:
    """Creating-request identity + policy snapshotted for every item (#441)."""

    key_id: str | None = None
    client_id: str | None = None
    tier_cap: str | None = None
    no_frontier: bool = False
    user: str | None = None
    boundary_profile: str | None = None
    kind: str = "master"  # master | virtual
    latency_budget_ms: int | None = None
    deadline_ms: int | None = None
    session_id: str | None = None
    user_agent: str | None = None
    team_id: str | None = None
    cache_scope: str = "global"
    # Creating-request linked-billing snapshot; user_profile refused on drain (#2410).
    billing_policy: dict[str, Any] | None = None


def batch_item_is_image_generation(endpoint: str | None, body: dict[str, Any] | None) -> bool:
    """True when a batch item should drain through /v1/images/generations (#2564)."""
    ep = (endpoint or "").strip().rstrip("/")
    if ep.endswith("/images/generations"):
        return True
    if not isinstance(body, dict):
        return False
    prompt = str(body.get("prompt") or "").strip()
    return bool(prompt) and "messages" not in body


def shape_batch_image_generation_response(payload: Any) -> dict[str, Any]:
    """Keep OpenRouter BatchImageGenerationResponse fields plus gateway image keys."""
    raw = payload if isinstance(payload, dict) else {}
    created = raw.get("created")
    if not isinstance(created, int):
        created = int(time.time())
    expires_at = raw.get("expires_at")
    if not isinstance(expires_at, int):
        expires_at = created + _IMAGE_URL_TTL_SECONDS
    data: list[dict[str, Any]] = []
    for item in raw.get("data") or []:
        if not isinstance(item, dict):
            continue
        row: dict[str, Any] = {}
        for key in ("url", "b64_json", "revised_prompt", "media_type"):
            if item.get(key) is not None:
                row[key] = item[key]
        if row:
            data.append(row)
    shaped: dict[str, Any] = {
        "created": created,
        "expires_at": expires_at,
        "data": data,
    }
    image_id = raw.get("id")
    if isinstance(image_id, str) and image_id.strip():
        shaped["id"] = image_id
    usage = raw.get("usage")
    if isinstance(usage, dict):
        shaped["usage"] = dict(usage)
    missing = raw.get("missing_images")
    if isinstance(missing, list):
        shaped["missing_images"] = list(missing)
    return shaped


def public_batch_results(rows: Any) -> list[dict[str, Any]]:
    """Forward known and unknown BatchResult objects; skip non-objects (#2564)."""
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def batch_visible_to_caller(job: BatchJob, claims: Any | None) -> bool:
    """Return whether auth claims may see this batch (#452).

    Master / no-auth sees everything. Virtual keys see only jobs whose
    ``governance.key_id`` matches; master-created / ownerless jobs stay
    master-only.
    """
    kind = getattr(claims, "kind", None) if claims is not None else None
    if kind != "virtual":
        return True
    gov = job.governance
    owner = gov.key_id if gov is not None else None
    if not owner:
        return False
    return owner == getattr(claims, "key_id", None)


def resolve_batch_results_bytes(
    job: BatchJob,
    file_store: Any | None,
) -> tuple[bytes | None, str]:
    """Load completed batch output JSONL for ``GET …/results`` (#2471).

    Returns ``(body, reason)`` where ``reason`` is ``ok``, ``incomplete``, or
    ``gone``. Missing/expired FileStore entries are ``gone`` (HTTP 503) so
    clients can distinguish "not ready" from "was ready, now drained".
    """
    output_id = (getattr(job, "output_file_id", None) or "").strip()
    if not output_id or getattr(job, "status", None) != STATUS_COMPLETED:
        return None, "incomplete"
    if file_store is None or not hasattr(file_store, "read_bytes"):
        return None, "gone"
    raw = file_store.read_bytes(output_id)
    if raw is None:
        return None, "gone"
    return raw, "ok"


@dataclass
class BatchItem:
    custom_id: str
    body: dict[str, Any]
    status: str = ITEM_PENDING
    response: dict[str, Any] | None = None
    error: str | dict[str, Any] | None = None


@dataclass
class BatchJob:
    id: str
    endpoint: str = "/v1/chat/completions"
    completion_window: str = "24h"
    status: str = STATUS_VALIDATING
    input_file_id: str | None = None
    output_file_id: str | None = None
    error_file_id: str | None = None
    created_at: int = field(default_factory=lambda: int(time.time()))
    in_progress_at: int | None = None
    completed_at: int | None = None
    failed_at: int | None = None
    cancelling_at: int | None = None
    cancelled_at: int | None = None
    expired_at: int | None = None
    expires_at: int | None = None
    metadata: dict[str, Any] | None = None
    callback_url: str | None = None
    governance: BatchGovernance | None = None
    items: list[BatchItem] = field(default_factory=list)
    errors: dict[str, Any] | None = None
    cancel_requested: bool = False
    results: list[dict[str, Any]] = field(default_factory=list)


def _normalize_requests(raw: Iterable[Any] | None) -> list[BatchItem]:
    items: list[BatchItem] = []
    if not raw:
        return items
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValueError(f"requests[{index}] must be an object")
        if "body" in entry and isinstance(entry["body"], dict):
            body = dict(entry["body"])
            custom_id = str(entry.get("custom_id") or f"req_{index}")
        elif "messages" in entry:
            body = dict(entry)
            custom_id = str(entry.get("custom_id") or f"req_{uuid.uuid4().hex[:8]}")
        elif "prompt" in entry:
            body = dict(entry)
            custom_id = str(entry.get("custom_id") or f"req_{uuid.uuid4().hex[:8]}")
        else:
            raise ValueError(
                f"requests[{index}] must be a chat-completion body, an "
                "image-generation body, or {custom_id, method, url, body}"
            )
        items.append(BatchItem(custom_id=custom_id, body=body))
    return items


def _job_to_payload(job: BatchJob) -> dict[str, Any]:
    gov = asdict(job.governance) if job.governance is not None else None
    return {
        "id": job.id,
        "endpoint": job.endpoint,
        "completion_window": job.completion_window,
        "status": job.status,
        "input_file_id": job.input_file_id,
        "output_file_id": job.output_file_id,
        "error_file_id": job.error_file_id,
        "created_at": job.created_at,
        "in_progress_at": job.in_progress_at,
        "completed_at": job.completed_at,
        "failed_at": job.failed_at,
        "cancelling_at": job.cancelling_at,
        "cancelled_at": job.cancelled_at,
        "expired_at": job.expired_at,
        "expires_at": job.expires_at,
        "metadata": job.metadata,
        "callback_url": job.callback_url,
        "governance": gov,
        "items": [asdict(item) for item in job.items],
        "errors": job.errors,
        "cancel_requested": job.cancel_requested,
        "results": job.results,
    }


def _job_from_payload(payload: dict[str, Any]) -> BatchJob:
    gov_raw = payload.get("governance")
    governance = BatchGovernance(**gov_raw) if isinstance(gov_raw, dict) else None
    items = [
        BatchItem(
            custom_id=str(item.get("custom_id") or ""),
            body=dict(item.get("body") or {}),
            status=str(item.get("status") or ITEM_PENDING),
            response=item.get("response"),
            error=item.get("error"),
        )
        for item in (payload.get("items") or [])
        if isinstance(item, dict)
    ]
    return BatchJob(
        id=str(payload["id"]),
        endpoint=str(payload.get("endpoint") or "/v1/chat/completions"),
        completion_window=str(payload.get("completion_window") or "24h"),
        status=str(payload.get("status") or STATUS_VALIDATING),
        input_file_id=payload.get("input_file_id"),
        output_file_id=payload.get("output_file_id"),
        error_file_id=payload.get("error_file_id"),
        created_at=int(payload.get("created_at") or time.time()),
        in_progress_at=payload.get("in_progress_at"),
        completed_at=payload.get("completed_at"),
        failed_at=payload.get("failed_at"),
        cancelling_at=payload.get("cancelling_at"),
        cancelled_at=payload.get("cancelled_at"),
        expired_at=payload.get("expired_at"),
        expires_at=payload.get("expires_at"),
        metadata=payload.get("metadata"),
        callback_url=payload.get("callback_url"),
        governance=governance,
        items=items,
        errors=payload.get("errors"),
        cancel_requested=bool(payload.get("cancel_requested")),
        results=list(payload.get("results") or []),
    )


class BatchStore:
    """Batch registry with optional SQLite durability (#443)."""

    def __init__(
        self,
        file_store: Any | None = None,
        *,
        path: str | Path | None = None,
        idle_probe: Callable[[], int] | None = None,
        yield_to_interactive: bool = True,
        idle_poll_seconds: float = 0.25,
    ) -> None:
        self._batches: dict[str, BatchJob] = {}
        self._order: list[str] = []
        self._lock = asyncio.Lock()
        self._db_lock = threading.Lock()
        self._worker_sem = asyncio.Semaphore(1)
        self._running: set[str] = set()
        self.file_store = file_store
        self.idle_probe = idle_probe
        self.yield_to_interactive = yield_to_interactive
        self.idle_poll_seconds = max(0.01, float(idle_poll_seconds))
        self.completion_webhook_url = ""
        self.completion_webhook_secret = ""
        self.completion_webhook_secret_previous = ""
        self.completion_webhook_redis_url = ""
        self.completion_webhook_metrics: Any | None = None
        self._webhook_notified: set[str] = set()
        self.path = Path(path).expanduser() if path else None
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as conn:
                conn.executescript(_SCHEMA)
            self._load_from_db()

    def _connect(self) -> sqlite3.Connection:
        assert self.path is not None
        return sqlite3.connect(self.path, timeout=5.0)

    def _load_from_db(self) -> None:
        if self.path is None:
            return
        try:
            with self._db_lock, self._connect() as conn:
                order_rows = conn.execute(
                    "SELECT batch_id FROM batch_order ORDER BY seq ASC"
                ).fetchall()
                payloads = {
                    row[0]: row[1]
                    for row in conn.execute("SELECT id, payload FROM batch_jobs").fetchall()
                }
        except AtRestDecryptError:
            raise
        except Exception:
            return
        for (batch_id,) in order_rows:
            raw = payloads.get(batch_id)
            if not raw:
                continue
            try:
                job = _job_from_payload(loads_json_maybe_sealed(raw))  # type: ignore[arg-type]
            except AtRestDecryptError:
                raise
            except (TypeError, ValueError, json.JSONDecodeError, KeyError):
                continue
            # Mid-flight items stay pending; retry once on resume (#443).
            self._batches[job.id] = job
            self._order.append(job.id)

    def _persist(self, job: BatchJob) -> None:
        if self.path is None:
            return
        payload = seal_text(json.dumps(_job_to_payload(job), ensure_ascii=False))
        try:
            with self._db_lock, self._connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO batch_jobs (id, payload, created_at) VALUES (?, ?, ?)",
                    (job.id, payload, int(job.created_at)),
                )
                exists = conn.execute(
                    "SELECT 1 FROM batch_order WHERE batch_id = ?", (job.id,)
                ).fetchone()
                if exists is None:
                    conn.execute(
                        "INSERT INTO batch_order (batch_id) VALUES (?)", (job.id,)
                    )
        except Exception as exc:  # noqa: BLE001
            log_gateway_event(
                "batch.persist_failed",
                {"batch_id": job.id, "error": str(exc)[:200]},
            )

    def create(
        self,
        *,
        endpoint: str = "/v1/chat/completions",
        completion_window: str = "24h",
        input_file_id: str | None = None,
        requests: list[Any] | None = None,
        metadata: dict[str, Any] | None = None,
        callback_url: str | None = None,
        governance: BatchGovernance | None = None,
    ) -> BatchJob:
        if not input_file_id and not requests:
            raise ValueError("Provide input_file_id or an inline requests array")

        line_errors: list[dict[str, Any]] = []
        resolved_requests = list(requests or [])
        if input_file_id and not resolved_requests:
            resolved_requests, line_errors = self._load_input_file(input_file_id)

        items = _normalize_requests(resolved_requests) if resolved_requests else []
        now = int(time.time())
        cb = (callback_url or "").strip() or None
        job = BatchJob(
            id=f"batch_{uuid.uuid4().hex}",
            endpoint=endpoint or "/v1/chat/completions",
            completion_window=completion_window or "24h",
            input_file_id=input_file_id,
            created_at=now,
            expires_at=now + 24 * 3600,
            metadata=metadata,
            callback_url=cb,
            governance=governance,
            items=items,
            status=STATUS_VALIDATING,
        )

        if line_errors and not items:
            job.status = STATUS_FAILED
            job.failed_at = now
            job.errors = {"object": "list", "data": line_errors}
            log_gateway_event(
                "batch.validation_failed",
                {"batch_id": job.id, "input_file_id": input_file_id, "errors": len(line_errors)},
            )
        elif not items:
            job.status = STATUS_FAILED
            job.failed_at = now
            job.errors = {
                "object": "list",
                "data": [
                    {
                        "code": "invalid_request",
                        "message": (
                            "input_file_id without uploaded file content is not "
                            "supported; upload via POST /v1/files or pass an "
                            "inline requests array"
                        ),
                        "param": "input_file_id",
                        "line": None,
                    }
                ],
            }
            log_gateway_event(
                "batch.validation_failed",
                {"batch_id": job.id, "input_file_id": input_file_id},
            )
        else:
            if line_errors:
                job.errors = {"object": "list", "data": line_errors}
            log_gateway_event(
                "batch.created",
                {
                    "batch_id": job.id,
                    "total": len(items),
                    "endpoint": job.endpoint,
                },
            )

        self._batches[job.id] = job
        self._order.append(job.id)
        self._persist(job)
        if job.status in _TERMINAL_STATUSES:
            self._notify_terminal(job)
        return job

    def _notify_terminal(self, job: BatchJob) -> None:
        """Best-effort signed completion webhook off the event loop (#2069)."""
        if job.status not in _TERMINAL_STATUSES:
            return
        if job.id in self._webhook_notified:
            return
        self._webhook_notified.add(job.id)
        url = (job.callback_url or self.completion_webhook_url or "").strip()
        # Always schedule so empty-URL soft-fail lives in one place.
        try:
            schedule_batch_completion_webhook(
                url=url,
                secret=self.completion_webhook_secret or "",
                previous_secret=self.completion_webhook_secret_previous or "",
                body=self.as_public(job),
                redis_url=self.completion_webhook_redis_url or "",
                metrics=self.completion_webhook_metrics,
            )
        except Exception as exc:  # noqa: BLE001 — finalizer must not crash
            log_gateway_event(
                "batch.completion_webhook_failed",
                {
                    "error": f"{type(exc).__name__}: {exc}",
                    "id": job.id,
                    "status": job.status,
                },
            )

    def _load_input_file(
        self, input_file_id: str
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        store = self.file_store
        if store is None:
            return [], [
                {
                    "code": "invalid_request",
                    "message": "files store is not configured",
                    "param": "input_file_id",
                    "line": None,
                }
            ]
        text = store.read_text(input_file_id)
        if text is None:
            return [], [
                {
                    "code": "invalid_request",
                    "message": f"unknown input_file_id: {input_file_id}",
                    "param": "input_file_id",
                    "line": None,
                }
            ]
        from daari.gateway.files import parse_batch_jsonl

        return parse_batch_jsonl(text)

    def get(self, batch_id: str) -> BatchJob | None:
        job = self._batches.get(batch_id)
        if job is None:
            return None
        if self._maybe_expire(job):
            self._persist(job)
            self._notify_terminal(job)
        return job

    def list_batches(
        self, *, limit: int = 100, owner_key_id: str | None = None
    ) -> list[BatchJob]:
        ids = list(reversed(self._order))
        out: list[BatchJob] = []
        for batch_id in ids:
            job = self.get(batch_id)
            if job is None:
                continue
            if owner_key_id is not None:
                gov = job.governance
                if gov is None or gov.key_id != owner_key_id:
                    continue
            out.append(job)
            if len(out) >= max(1, min(limit, 1000)):
                break
        return out

    def erase_subject(
        self,
        *,
        key_id: str | None = None,
        team_id: str | None = None,
        user: str | None = None,
        dry_run: bool = False,
    ) -> int:
        """Remove batches whose governance matches the subject (#1130)."""
        key_id = (key_id or "").strip() or None
        team_id = (team_id or "").strip() or None
        user = (user or "").strip() or None
        if not key_id and not team_id and not user:
            return 0

        def matches(job: BatchJob) -> bool:
            gov = job.governance
            if gov is None:
                return False
            if key_id and gov.key_id == key_id:
                return True
            if team_id and gov.team_id == team_id:
                return True
            if user and gov.user == user:
                return True
            return False

        doomed = [job.id for job in list(self._batches.values()) if matches(job)]
        if dry_run:
            return len(doomed)
        for batch_id in doomed:
            self._delete_job(batch_id)
        return len(doomed)

    def prune_older_than(self, cutoff_epoch: float, *, dry_run: bool = False) -> int:
        """Delete batch jobs with created_at older than cutoff (#1136)."""
        cutoff = int(cutoff_epoch)
        doomed = [
            job.id
            for job in list(self._batches.values())
            if int(job.created_at) < cutoff
        ]
        if dry_run:
            return len(doomed)
        for batch_id in doomed:
            self._delete_job(batch_id)
        return len(doomed)

    def _delete_job(self, batch_id: str) -> None:
        self._batches.pop(batch_id, None)
        self._order = [item for item in self._order if item != batch_id]
        if self.path is not None:
            try:
                with self._db_lock, self._connect() as conn:
                    conn.execute("DELETE FROM batch_jobs WHERE id = ?", (batch_id,))
                    conn.execute(
                        "DELETE FROM batch_order WHERE batch_id = ?", (batch_id,)
                    )
            except Exception:
                pass

    def cancel(self, batch_id: str) -> BatchJob | None:
        job = self.get(batch_id)
        if job is None:
            return None
        if job.status in {
            STATUS_COMPLETED,
            STATUS_FAILED,
            STATUS_CANCELLED,
            STATUS_EXPIRED,
        }:
            return job
        now = int(time.time())
        job.cancel_requested = True
        became_terminal = False
        if job.status == STATUS_VALIDATING or batch_id not in self._running:
            self._mark_remaining_skipped(job)
            job.status = STATUS_CANCELLED
            job.cancelling_at = now
            job.cancelled_at = now
            became_terminal = True
        else:
            job.status = STATUS_CANCELLING
            job.cancelling_at = now
        log_gateway_event("batch.cancel_requested", {"batch_id": job.id})
        self._persist(job)
        if became_terminal:
            self._notify_terminal(job)
        return job

    def as_public(self, job: BatchJob) -> dict[str, Any]:
        completed = sum(1 for item in job.items if item.status == ITEM_COMPLETED)
        failed = sum(1 for item in job.items if item.status == ITEM_FAILED)
        payload: dict[str, Any] = {
            "id": job.id,
            "object": "batch",
            "endpoint": job.endpoint,
            "errors": job.errors,
            "input_file_id": job.input_file_id,
            "completion_window": job.completion_window,
            "status": job.status,
            "output_file_id": job.output_file_id,
            "error_file_id": job.error_file_id,
            "created_at": job.created_at,
            "in_progress_at": job.in_progress_at,
            "expires_at": job.expires_at,
            "finalizing_at": None,
            "completed_at": job.completed_at,
            "failed_at": job.failed_at,
            "expired_at": job.expired_at,
            "cancelling_at": job.cancelling_at,
            "cancelled_at": job.cancelled_at,
            "request_counts": {
                "total": len(job.items),
                "completed": completed,
                "failed": failed,
            },
            "metadata": job.metadata,
        }
        public_results = public_batch_results(job.results)
        if public_results:
            payload["results"] = public_results
        skipped = sum(1 for item in job.items if item.status == ITEM_SKIPPED)
        if skipped:
            payload["request_counts"]["skipped"] = skipped
        return payload

    def schedule(self, batch_id: str, execute_one: ExecuteOne) -> None:
        """Fire-and-forget worker; safe to call from a request handler."""
        job = self.get(batch_id)
        if job is None or not job.items:
            return
        if job.status not in {STATUS_VALIDATING, STATUS_IN_PROGRESS}:
            return
        asyncio.create_task(self.run_job(batch_id, execute_one))

    def resume_incomplete(self, execute_one: ExecuteOne) -> int:
        """Re-queue validating/in_progress jobs after a restart (#443)."""
        return self.resume_incomplete_with(lambda _batch_id: execute_one)

    def resume_incomplete_with(
        self, factory: Callable[[str], ExecuteOne]
    ) -> int:
        """Like resume_incomplete but builds a per-job executor (governance)."""
        resumed = 0
        for batch_id in list(self._order):
            job = self.get(batch_id)
            if job is None:
                continue
            if job.status not in {STATUS_VALIDATING, STATUS_IN_PROGRESS}:
                continue
            if not any(item.status == ITEM_PENDING for item in job.items):
                continue
            self.schedule(batch_id, factory(batch_id))
            resumed += 1
        if resumed:
            log_gateway_event("batch.resume", {"count": resumed})
        return resumed

    def _maybe_expire(self, job: BatchJob) -> bool:
        if job.status in {
            STATUS_COMPLETED,
            STATUS_FAILED,
            STATUS_CANCELLED,
            STATUS_EXPIRED,
        }:
            return False
        if job.expires_at is None or int(time.time()) < int(job.expires_at):
            return False
        if not any(item.status == ITEM_PENDING for item in job.items):
            return False
        now = int(time.time())
        self._mark_remaining_skipped(job)
        job.status = STATUS_EXPIRED
        job.expired_at = now
        log_gateway_event("batch.expired", {"batch_id": job.id})
        return True

    async def run_job(self, batch_id: str, execute_one: ExecuteOne) -> None:
        async with self._worker_sem:
            job = self.get(batch_id)
            if job is None:
                return
            if job.status in {
                STATUS_COMPLETED,
                STATUS_FAILED,
                STATUS_CANCELLED,
                STATUS_EXPIRED,
            }:
                return
            if job.cancel_requested:
                self._mark_remaining_skipped(job)
                now = int(time.time())
                job.status = STATUS_CANCELLED
                job.cancelled_at = job.cancelled_at or now
                job.cancelling_at = job.cancelling_at or now
                self._persist(job)
                self._notify_terminal(job)
                return
            if not job.items or job.status == STATUS_FAILED:
                return

            self._running.add(batch_id)
            job.status = STATUS_IN_PROGRESS
            job.in_progress_at = job.in_progress_at or int(time.time())
            self._persist(job)
            log_gateway_event(
                "batch.in_progress",
                {"batch_id": job.id, "total": len(job.items)},
            )
            try:
                for item in job.items:
                    if job.cancel_requested:
                        self._mark_remaining_skipped(job)
                        break
                    if self._maybe_expire(job):
                        break
                    if item.status != ITEM_PENDING:
                        continue
                    if not await self._wait_for_idle(job):
                        break
                    try:
                        response = await execute_one(item.body)
                        item.response = response
                        item.status = ITEM_COMPLETED
                        job.results.append(
                            {
                                "id": f"batch_req_{uuid.uuid4().hex[:12]}",
                                "custom_id": item.custom_id,
                                "response": {
                                    "status_code": 200,
                                    "request_id": None,
                                    "body": response,
                                },
                                "error": None,
                            }
                        )
                    except BatchItemRejected as exc:
                        item.status = ITEM_FAILED
                        item.error = exc.error
                        error_type = str(exc.error.get("type") or exc.error.get("code") or "")
                        if error_type == "budget_exceeded":
                            status_code = 402
                        elif error_type in {"rate_limit_error", "rate_limit"}:
                            status_code = 429
                        elif error_type == "model_not_allowed":
                            status_code = 403
                        elif error_type == "model_retired":
                            status_code = 410
                        else:
                            status_code = 400
                        job.results.append(
                            {
                                "id": f"batch_req_{uuid.uuid4().hex[:12]}",
                                "custom_id": item.custom_id,
                                "response": {
                                    "status_code": status_code,
                                    "request_id": None,
                                    "body": None,
                                },
                                "error": dict(exc.error),
                            }
                        )
                        log_gateway_event(
                            "batch.item_failed",
                            {
                                "batch_id": job.id,
                                "custom_id": item.custom_id,
                                "error": str(exc.error.get("message") or exc)[:200],
                            },
                        )
                    except Exception as exc:  # noqa: BLE001 — per-item failure
                        item.status = ITEM_FAILED
                        item.error = str(exc)[:500]
                        job.results.append(
                            {
                                "id": f"batch_req_{uuid.uuid4().hex[:12]}",
                                "custom_id": item.custom_id,
                                "response": None,
                                "error": {"code": "server_error", "message": item.error},
                            }
                        )
                        log_gateway_event(
                            "batch.item_failed",
                            {
                                "batch_id": job.id,
                                "custom_id": item.custom_id,
                                "error": str(item.error)[:200],
                            },
                        )
                    self._persist(job)

                now = int(time.time())
                if job.status == STATUS_EXPIRED:
                    self._persist(job)
                    self._notify_terminal(job)
                elif job.cancel_requested:
                    self._mark_remaining_skipped(job)
                    job.status = STATUS_CANCELLED
                    job.cancelled_at = now
                    self._persist(job)
                    log_gateway_event("batch.cancelled", {"batch_id": job.id})
                    self._notify_terminal(job)
                else:
                    job.status = STATUS_COMPLETED
                    job.completed_at = now
                    self._write_result_files(job)
                    self._persist(job)
                    log_gateway_event(
                        "batch.completed",
                        {
                            "batch_id": job.id,
                            "completed": sum(
                                1 for i in job.items if i.status == ITEM_COMPLETED
                            ),
                            "failed": sum(
                                1 for i in job.items if i.status == ITEM_FAILED
                            ),
                            "output_file_id": job.output_file_id,
                            "error_file_id": job.error_file_id,
                        },
                    )
                    self._notify_terminal(job)
            finally:
                self._running.discard(batch_id)

    async def _wait_for_idle(self, job: BatchJob) -> bool:
        """Block until interactive load clears, or cancel/expire wins (#444).

        Returns False when the worker should stop the job loop.
        """
        if not self.yield_to_interactive or self.idle_probe is None:
            return True
        logged = False
        while True:
            if job.cancel_requested:
                return False
            if self._maybe_expire(job):
                return False
            load = 0
            try:
                load = int(self.idle_probe() or 0)
            except Exception:
                load = 0
            if load <= 0:
                return True
            if not logged:
                log_gateway_event(
                    "batch.waiting_for_idle",
                    {
                        "batch_id": job.id,
                        "interactive_in_flight": load,
                    },
                )
                logged = True
            await asyncio.sleep(self.idle_poll_seconds)

    def _write_result_files(self, job: BatchJob) -> None:
        """Persist OpenAI-shaped JSONL output/error files when a store is wired."""
        store = self.file_store
        if store is None or not job.results:
            return
        owner_key_id = job.governance.key_id if job.governance is not None else None
        try:
            output = store.write_jsonl(
                lines=job.results,
                filename=f"{job.id}_output.jsonl",
                purpose="batch_output",
                owner_key_id=owner_key_id,
            )
            job.output_file_id = output.id
            failed_lines = [row for row in job.results if row.get("error") is not None]
            if failed_lines:
                error_file = store.write_jsonl(
                    lines=failed_lines,
                    filename=f"{job.id}_errors.jsonl",
                    purpose="batch_output",
                    owner_key_id=owner_key_id,
                )
                job.error_file_id = error_file.id
        except Exception as exc:  # noqa: BLE001 — results still available inline
            log_gateway_event(
                "batch.result_files_failed",
                {"batch_id": job.id, "error": str(exc)[:200]},
            )

    @staticmethod
    def _mark_remaining_skipped(job: BatchJob) -> None:
        for item in job.items:
            if item.status == ITEM_PENDING:
                item.status = ITEM_SKIPPED

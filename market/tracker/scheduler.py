"""Background scheduler + job queue.

A ticker thread looks every 20 s for items whose discovery (default hourly) or
price check (default every 10 min) is due and queues them; a single worker
thread runs one job at a time, processing several items in parallel inside it.
Manual "run now" requests jump the queue. An item is never queued twice: if it
is already waiting or running, the request merges into that job.
"""

from __future__ import annotations

import collections
import concurrent.futures
import itertools
import json
import logging
import threading
import time
import traceback
from dataclasses import dataclass, field
from typing import Any

from scraper.http import HttpClient

from . import db, deals, engine

log = logging.getLogger("tracker.scheduler")

TICK_SECONDS = 20
REFS_EVERY = 1800   # seconds between market-reference freshness checks


@dataclass
class Job:
    id: int
    kind: str                      # discover | track
    item_ids: list[int]
    trigger: str                   # schedule | manual
    created: float = field(default_factory=time.time)
    started: float | None = None
    finished: float | None = None
    status: str = "queued"         # queued | running | done | failed | cancelled
    done: int = 0
    current: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    run_id: int | None = None
    cancel: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id, "kind": self.kind, "trigger": self.trigger,
            "status": self.status, "total": len(self.item_ids), "done": self.done,
            "current": list(self.current), "created": self.created,
            "started": self.started, "finished": self.finished, "stats": self.stats,
            "run_id": self.run_id,
        }


class Scheduler:
    def __init__(self) -> None:
        self._cv = threading.Condition()
        self._queue: list[Job] = []
        self._current: Job | None = None
        self._recent: collections.deque[Job] = collections.deque(maxlen=10)
        self._ids = itertools.count(1)
        self._threads: list[threading.Thread] = []
        self._stop = threading.Event()
        self.started_at = time.time()
        self.last_tick: float | None = None
        self._refs_checked = 0.0

    # -- lifecycle -------------------------------------------------------
    def start(self) -> None:
        if self._threads:
            return
        self._recover_runs()
        for target, name in ((self._worker, "tracker-worker"), (self._ticker, "tracker-ticker")):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)
        log.info("scheduler started")

    def stop(self) -> None:
        self._stop.set()
        with self._cv:
            if self._current:
                self._current.cancel = True
            self._cv.notify_all()

    @staticmethod
    def _recover_runs() -> None:
        """Runs left 'running' by a crash/redeploy are closed as interrupted."""
        with db.tx() as con:
            con.execute("UPDATE runs SET status = 'interrupted', finished_at = ? "
                        "WHERE status = 'running'", (db.now(),))

    # -- queue -----------------------------------------------------------
    def _pending_ids(self) -> set[int]:
        ids: set[int] = set()
        for job in self._queue:
            ids.update(job.item_ids)
        if self._current:
            ids.update(self._current.item_ids)
        return ids

    def enqueue(self, kind: str, item_ids: list[int] | None = None, trigger: str = "manual") -> Job | None:
        if kind not in ("discover", "track"):
            raise ValueError("kind must be discover or track")
        if item_ids is None:
            item_ids = [item["id"] for item in db.list_items(enabled_only=True)]
        with self._cv:
            running = set(self._current.item_ids) if self._current and self._current.kind == kind else set()
            wanted = [i for i in dict.fromkeys(item_ids) if i not in running]
            if not wanted:
                return self._current
            for job in self._queue:
                if job.kind == kind and job.trigger == trigger:
                    job.item_ids += [i for i in wanted if i not in job.item_ids]
                    if trigger == "manual":
                        self._queue.remove(job)
                        self._queue.insert(0, job)
                    self._cv.notify_all()
                    return job
            job = Job(id=next(self._ids), kind=kind, item_ids=wanted, trigger=trigger)
            if trigger == "manual":
                # manual discovery first, then manual tracking, then the schedule
                pos = 0 if kind == "discover" else sum(1 for j in self._queue if j.trigger == "manual")
                self._queue.insert(pos, job)
            else:
                self._queue.append(job)
            self._cv.notify_all()
            log.info("queued %s job #%s (%d items, %s)", kind, job.id, len(wanted), trigger)
            return job

    def cancel(self, job_id: int | None = None) -> bool:
        with self._cv:
            if self._current and (job_id is None or self._current.id == job_id):
                self._current.cancel = True
                return True
            for job in list(self._queue):
                if job_id is None or job.id == job_id:
                    job.status = "cancelled"
                    self._queue.remove(job)
                    self._recent.appendleft(job)
                    return True
        return False

    # -- threads ---------------------------------------------------------
    def _worker(self) -> None:
        while not self._stop.is_set():
            with self._cv:
                while not self._queue and not self._stop.is_set():
                    self._cv.wait(timeout=5)
                if self._stop.is_set():
                    return
                job = self._queue.pop(0)
                self._current = job
            try:
                self._run(job)
            except Exception:  # noqa: BLE001 - the worker must survive anything
                log.error("job #%s crashed:\n%s", job.id, traceback.format_exc())
                job.status = "failed"
            finally:
                job.finished = time.time()
                with self._cv:
                    self._current = None
                    self._recent.appendleft(job)

    def _ticker(self) -> None:
        while not self._stop.wait(TICK_SECONDS if self.last_tick else 3):
            self.last_tick = time.time()
            try:
                self.tick()
            except Exception:  # noqa: BLE001
                log.error("tick failed:\n%s", traceback.format_exc())

    def tick(self) -> None:
        settings = db.get_settings()
        if settings.get("paused"):
            return
        now = time.time()
        if now - self._refs_checked >= REFS_EVERY:
            self._refs_checked = now
            deals.refresh_async()
        with self._cv:
            pending = self._pending_ids()
        with_listings = {r["item_id"] for r in db.rows(
            "SELECT DISTINCT item_id FROM listings WHERE status != 'excluded'")}
        discover, track = [], []
        for item in db.list_items(enabled_only=True):
            if item["id"] in pending:
                continue
            d_every = (item.get("discover_interval") or settings["discover_interval"]) * 60
            t_every = (item.get("track_interval") or settings["track_interval"]) * 60
            last_d = item.get("last_discovery_at")
            last_c = item.get("last_checked_at")
            if last_d is None or now - last_d >= d_every:
                discover.append(item["id"])
            elif item["id"] in with_listings and (last_c is None or now - last_c >= t_every):
                track.append(item["id"])
        if discover:
            self.enqueue("discover", discover, trigger="schedule")
        if track:
            self.enqueue("track", track, trigger="schedule")

    # -- running ---------------------------------------------------------
    def _run(self, job: Job) -> None:
        settings = db.get_settings()
        enabled = engine.enabled_stores(settings)
        job.status = "running"
        job.started = time.time()
        with db.tx() as con:
            cur = con.execute("INSERT INTO runs(kind, trigger, started_at, items) VALUES(?, ?, ?, ?)",
                              (job.kind, job.trigger, int(job.started), len(job.item_ids)))
            job.run_id = cur.lastrowid
        log.info("run #%s: %s %d items on %d stores", job.run_id, job.kind, len(job.item_ids), len(enabled))

        client = HttpClient(min_interval=0.5, timeout=18, retries=2)
        cache = engine.JobCache(client, int(settings["per_store_limit"]))
        totals = {"seen": 0, "new": 0, "changes": 0, "gone": 0, "items_ok": 0,
                  "items_failed": 0, "items_skipped": 0}
        store_errors: dict[str, int] = collections.Counter()
        lock = threading.Lock()

        def one(item_id: int) -> None:
            if job.cancel:
                return
            item = db.get_item(item_id)
            if not item or not item["enabled"]:
                with lock:
                    job.done += 1
                return
            with lock:
                job.current.append(item["name"])
            try:
                stats = engine.process_item(item, job.kind, cache, settings, enabled,
                                            int(settings["store_workers"]))
                with lock:
                    if stats.get("skipped"):
                        totals["items_skipped"] += 1
                    else:
                        totals["items_ok"] += 1
                    for key in ("seen", "new", "changes", "gone"):
                        totals[key] += stats.get(key, 0)
                    for store in stats.get("errors", {}):
                        store_errors[store] += 1
            except Exception as exc:  # noqa: BLE001
                log.error("item %s (%s) failed: %s", item_id, item["name"], exc)
                with lock:
                    totals["items_failed"] += 1
            finally:
                with lock:
                    job.done += 1
                    if item["name"] in job.current:
                        job.current.remove(item["name"])
                    job.stats = {**totals, "store_errors": dict(store_errors)}

        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, int(settings["concurrency"]))) as pool:
            list(pool.map(one, job.item_ids))

        cache.flush_health()
        job.status = "cancelled" if job.cancel else ("failed" if totals["items_failed"] and not totals["items_ok"] else "done")
        job.stats = {**totals, "store_errors": dict(store_errors),
                     "duration_s": round(time.time() - job.started, 1)}
        with db.tx() as con:
            con.execute("UPDATE runs SET finished_at = ?, status = ?, stats = ? WHERE id = ?",
                        (db.now(), job.status, json.dumps(job.stats), job.run_id))
        log.info("run #%s %s in %.0fs: %s", job.run_id, job.status, time.time() - job.started, totals)

    # -- status ----------------------------------------------------------
    def status(self) -> dict[str, Any]:
        settings = db.get_settings()
        with self._cv:
            current = self._current.public() if self._current else None
            queue = [job.public() for job in self._queue]
            recent = [job.public() for job in self._recent]
        items = db.list_items(enabled_only=True)
        now = time.time()

        def next_due(kind: str) -> float | None:
            best = None
            for item in items:
                if kind == "discover":
                    last = item.get("last_discovery_at")
                    every = (item.get("discover_interval") or settings["discover_interval"]) * 60
                else:
                    last = item.get("last_checked_at")
                    every = (item.get("track_interval") or settings["track_interval"]) * 60
                due = now if last is None else last + every
                best = due if best is None else min(best, due)
            return best

        return {
            "running": bool(self._threads) and not self._stop.is_set(),
            "paused": bool(settings.get("paused")),
            "current": current,
            "queue": queue,
            "recent": recent,
            "next_discover": next_due("discover"),
            "next_track": next_due("track"),
            "last_tick": self.last_tick,
            "now": now,
        }


SCHEDULER = Scheduler()

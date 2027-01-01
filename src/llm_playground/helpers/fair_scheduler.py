"""Tenant fairness (Weighted Deficit Round Robin) and workload isolation."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Literal

from fastapi import HTTPException

WorkloadType = Literal["chat", "stream", "embeddings", "probe", "management"]

DEFAULT_WORKLOAD_LIMITS: dict[WorkloadType, int] = {
    "chat": 100,
    "stream": 50,
    "embeddings": 50,
    "probe": 10,
    "management": 25,
}


@dataclass(slots=True)
class _QueuedWaiter:
    tenant_id: str
    cost: int
    deadline: float
    future: asyncio.Future[bool]
    cancelled: bool = False


@dataclass(slots=True)
class _TenantQueue:
    weight: int = 1
    deficit: int = 0
    waiters: deque[_QueuedWaiter] = field(default_factory=deque)


class WeightedDeficitScheduler:
    """Bounded weighted deficit round-robin admission scheduler for tenant fairness.

    Prevents a single noisy tenant from starving other tenants when global gateway
    capacity is saturated. Queued requests carry explicit deadlines and bounded
    per-tenant / global depths so overload produces fast 429/503 backpressure.
    """

    def __init__(
        self,
        *,
        max_concurrent: int = 100,
        max_queue_per_tenant: int = 32,
        max_global_queue: int = 256,
        quantum: int = 1,
        default_deadline_seconds: float = 5.0,
    ) -> None:
        self._max_concurrent = max_concurrent
        self._max_queue_per_tenant = max_queue_per_tenant
        self._max_global_queue = max_global_queue
        self._quantum = quantum
        self._default_deadline = default_deadline_seconds

        self._active = 0
        self._total_queued = 0
        self._tenants: dict[str, _TenantQueue] = {}
        self._rr_order: deque[str] = deque()
        self._tenant_weights: dict[str, int] = {}

    def set_tenant_weight(self, tenant_id: str, weight: int) -> None:
        self._tenant_weights[tenant_id] = max(1, weight)
        if tenant_id in self._tenants:
            self._tenants[tenant_id].weight = max(1, weight)

    def _get_or_create_queue(self, tenant_id: str) -> _TenantQueue:
        q = self._tenants.get(tenant_id)
        if q is None:
            q = _TenantQueue(weight=self._tenant_weights.get(tenant_id, 1))
            self._tenants[tenant_id] = q
        return q

    def _dispatch_next(self) -> None:
        """Select the next eligible waiter using Weighted Deficit Round Robin."""
        now = time.monotonic()
        while self._active < self._max_concurrent and self._rr_order:
            dispatched = False
            rounds = len(self._rr_order)
            for _ in range(rounds):
                tid = self._rr_order[0]
                tq = self._tenants.get(tid)
                if tq is None or not tq.waiters:
                    self._rr_order.popleft()
                    continue

                # Drop expired/cancelled waiters at head of tenant queue.
                while tq.waiters and (tq.waiters[0].cancelled or tq.waiters[0].deadline <= now):
                    expired = tq.waiters.popleft()
                    self._total_queued = max(0, self._total_queued - 1)
                    if not expired.future.done():
                        expired.future.set_result(False)

                if not tq.waiters:
                    self._rr_order.popleft()
                    tq.deficit = 0
                    continue

                tq.deficit += tq.weight * self._quantum
                head = tq.waiters[0]
                if tq.deficit >= head.cost:
                    tq.deficit -= head.cost
                    tq.waiters.popleft()
                    self._total_queued = max(0, self._total_queued - 1)
                    if not head.future.done():
                        self._active += 1
                        head.future.set_result(True)
                        dispatched = True
                    if tq.waiters:
                        self._rr_order.rotate(-1)
                    else:
                        self._rr_order.popleft()
                        tq.deficit = 0
                    break
                self._rr_order.rotate(-1)

            if not dispatched and not self._rr_order:
                break

    @asynccontextmanager
    async def admit(
        self,
        tenant_id: str,
        *,
        cost: int = 1,
        deadline_seconds: float | None = None,
    ) -> AsyncIterator[None]:
        """Acquire a fair-scheduled execution slot for tenant_id or raise 429/503."""
        if self._active < self._max_concurrent and self._total_queued == 0:
            self._active += 1
            try:
                yield
            finally:
                self._active = max(0, self._active - 1)
                self._dispatch_next()
            return

        tq = self._get_or_create_queue(tenant_id)
        if len(tq.waiters) >= self._max_queue_per_tenant:
            raise HTTPException(
                status_code=429,
                detail="Tenant admission queue limit reached.",
                headers={"Retry-After": "1"},
            )
        if self._total_queued >= self._max_global_queue:
            raise HTTPException(
                status_code=503,
                detail="Global gateway admission queue capacity reached.",
                headers={"Retry-After": "1"},
            )

        timeout = deadline_seconds if deadline_seconds is not None else self._default_deadline
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        waiter = _QueuedWaiter(
            tenant_id=tenant_id,
            cost=max(1, cost),
            deadline=time.monotonic() + timeout,
            future=fut,
        )
        tq.waiters.append(waiter)
        self._total_queued += 1
        if tenant_id not in self._rr_order:
            self._rr_order.append(tenant_id)

        admitted = False
        try:
            admitted = await asyncio.wait_for(asyncio.shield(fut), timeout=timeout)
        except TimeoutError as exc:
            waiter.cancelled = True
            raise HTTPException(
                status_code=503,
                detail="Request queue deadline exceeded.",
                headers={"Retry-After": "1"},
            ) from exc
        except asyncio.CancelledError:
            waiter.cancelled = True
            raise
        if not admitted:
            raise HTTPException(
                status_code=503,
                detail="Request queue deadline exceeded.",
                headers={"Retry-After": "1"},
            )
        try:
            yield
        finally:
            self._active = max(0, self._active - 1)
            self._dispatch_next()


class WorkloadIsolationGuard:
    """Enforces independent concurrency pools per workload type."""

    def __init__(self, limits: dict[WorkloadType, int] | None = None) -> None:
        merged = dict(DEFAULT_WORKLOAD_LIMITS)
        if limits:
            merged.update(limits)
        self._limits = merged
        self._active: dict[WorkloadType, int] = {k: 0 for k in merged}

    def active_count(self, workload: WorkloadType) -> int:
        return self._active.get(workload, 0)

    @asynccontextmanager
    async def acquire(self, workload: WorkloadType) -> AsyncIterator[None]:
        limit = self._limits.get(workload, 50)
        current = self._active.get(workload, 0)
        if current >= limit:
            raise HTTPException(
                status_code=503,
                detail=f"Workload '{workload}' concurrency limit reached.",
                headers={"Retry-After": "1"},
            )
        self._active[workload] = current + 1
        try:
            yield
        finally:
            self._active[workload] = max(0, self._active.get(workload, 1) - 1)

"""Reusable one-worker-per-sport polling and cache manager.

The manager intentionally knows nothing about MLB. A sport-specific wrapper can
supply either a per-key fetch function or a batch fetch function. Batch mode lets a
sport download one league-wide payload and fan the results out to every subscribed
button locally.
"""

from __future__ import annotations

from dataclasses import dataclass
import threading
import time
import weakref
from typing import Callable, Generic, Hashable, Mapping, TypeVar


K = TypeVar("K", bound=Hashable)
R = TypeVar("R")


@dataclass(frozen=True)
class _Subscription:
    key: K
    live_interval: int
    idle_interval: int
    callback_name: str


class SharedPollingManager(Generic[K, R]):
    """Share one worker thread and one cache across all actions for a sport.

    In ordinary mode each distinct key is fetched independently, while duplicate
    action instances following the same key share one request and one cached result.

    In batch mode, whenever any subscribed key is due, the sport adapter receives
    the active key set and may satisfy all of them with one network request. A batch
    adapter may return a superset of the requested keys; those extra results are
    cached too. That is useful for league-wide schedule feeds because a newly added
    team can often be served immediately from the most recent league response.
    """

    def __init__(
        self,
        *,
        name: str,
        fetch_fn: Callable[[K], R] | None = None,
        batch_fetch_fn: Callable[[set[K]], Mapping[K, R]] | None = None,
        classify_fn: Callable[[R], str],
        error_result_fn: Callable[[K, R | None, Exception], R],
        offseason_interval: int = 3600,
        error_retry_interval: int = 30,
        force_refresh_min_age: float = 2.0,
        batch_all_subscribed: bool = True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if fetch_fn is None and batch_fetch_fn is None:
            raise ValueError("SharedPollingManager needs fetch_fn or batch_fetch_fn")

        self.name = name
        self._fetch_fn = fetch_fn
        self._batch_fetch_fn = batch_fetch_fn
        self._classify_fn = classify_fn
        self._error_result_fn = error_result_fn
        self.offseason_interval = max(1, int(offseason_interval))
        self.error_retry_interval = max(1, int(error_retry_interval))
        self.force_refresh_min_age = max(0.0, float(force_refresh_min_age))
        self.batch_all_subscribed = bool(batch_all_subscribed)
        self._clock = clock

        self._condition = threading.Condition(threading.RLock())
        self._subscriptions: weakref.WeakKeyDictionary[object, _Subscription] = weakref.WeakKeyDictionary()
        self._cache: dict[K, R] = {}
        self._last_fetch: dict[K, float] = {}
        self._next_due: dict[K, float] = {}
        self._worker: threading.Thread | None = None
        self._shutdown = False
        self._network_polls = 0

    def subscribe(
        self,
        owner: object,
        *,
        key: K,
        live_interval: int,
        idle_interval: int,
        callback_name: str,
        force_refresh: bool = False,
    ) -> None:
        """Add/update a subscriber and optionally request a fresh network poll."""
        cached: R | None = None
        with self._condition:
            self._subscriptions[owner] = _Subscription(
                key=key,
                live_interval=max(1, int(live_interval)),
                idle_interval=max(1, int(idle_interval)),
                callback_name=callback_name,
            )
            now = self._clock()
            cached = self._cache.get(key)
            last_fetch = self._last_fetch.get(key)
            if key not in self._next_due:
                if cached is not None and last_fetch is not None:
                    # Batch adapters can cache teams that did not yet have a button.
                    # Reuse that fresh league result instead of immediately fetching
                    # the league again when a new button is added.
                    self._next_due[key] = last_fetch + self._interval_for_key_locked(key, cached)
                    if force_refresh and (now - last_fetch) >= self.force_refresh_min_age:
                        self._next_due[key] = now
                else:
                    self._next_due[key] = now
            elif force_refresh:
                # Coalesce many action instances becoming ready at once. A fresh
                # shared result is already good enough for all of them.
                if last_fetch is None or (now - last_fetch) >= self.force_refresh_min_age:
                    self._next_due[key] = min(self._next_due.get(key, now), now)
            else:
                self._pull_due_time_forward_locked(key, now)

            self._ensure_worker_locked()
            self._condition.notify_all()

        # Cached delivery is synchronous and network-free. This lets a page redraw
        # immediately while the shared worker decides whether a refresh is due.
        if cached is not None:
            self._deliver(owner, callback_name, cached)

    def unsubscribe(self, owner: object) -> None:
        with self._condition:
            self._subscriptions.pop(owner, None)
            self._condition.notify_all()

    def request_refresh(self, key: K | None = None) -> None:
        """Mark one subscribed key, or all subscribed keys, due immediately."""
        with self._condition:
            now = self._clock()
            subscribed_keys = self._subscribed_keys_locked()
            targets = subscribed_keys if key is None else ({key} if key in subscribed_keys else set())
            for target in targets:
                self._next_due[target] = now
            self._ensure_worker_locked()
            self._condition.notify_all()

    def cached_result(self, key: K) -> R | None:
        with self._condition:
            return self._cache.get(key)

    def diagnostics(self) -> dict[str, int | bool]:
        """Small introspection helper for tests and future diagnostics UI."""
        with self._condition:
            return {
                "subscribers": len(self._subscriptions),
                "subscribed_keys": len(self._subscribed_keys_locked()),
                "cached_keys": len(self._cache),
                "worker_alive": bool(self._worker and self._worker.is_alive()),
                "batch_mode": self._batch_fetch_fn is not None,
                "network_polls": self._network_polls,
            }

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the worker. Primarily useful for tests/plugin teardown."""
        with self._condition:
            self._shutdown = True
            worker = self._worker
            self._condition.notify_all()
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=timeout)

    def _ensure_worker_locked(self) -> None:
        if self._shutdown:
            return
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(
            target=self._run,
            name=f"{self.name}-SharedPoller",
            daemon=True,
        )
        self._worker.start()

    def _run(self) -> None:
        while True:
            with self._condition:
                if self._shutdown:
                    return

                subscribed_keys = self._subscribed_keys_locked()
                if not subscribed_keys:
                    # Keep the single daemon thread asleep instead of continually
                    # tearing it down/recreating it as pages are switched.
                    self._condition.wait()
                    continue

                now = self._clock()
                for key in subscribed_keys:
                    self._next_due.setdefault(key, now)

                due_keys = {key for key in subscribed_keys if self._next_due.get(key, now) <= now}
                if not due_keys:
                    next_due = min(self._next_due[key] for key in subscribed_keys)
                    self._condition.wait(timeout=max(0.0, next_due - now))
                    continue

                if self._batch_fetch_fn is not None and self.batch_all_subscribed:
                    poll_keys = set(subscribed_keys)
                else:
                    poll_keys = set(due_keys)

            # Fetch outside the condition so action/UI callbacks can update
            # subscriptions without waiting for network I/O.
            if self._batch_fetch_fn is not None:
                self._poll_batch(poll_keys)
            else:
                for key in poll_keys:
                    self._poll_key(key)

    def _poll_key(self, key: K) -> None:
        with self._condition:
            if key not in self._subscribed_keys_locked():
                return
            previous = self._cache.get(key)

        failed = False
        try:
            # Guaranteed non-None because _poll_key is only used outside batch mode.
            result = self._fetch_fn(key)  # type: ignore[misc]
        except Exception as exc:  # network/parsing failure is converted to a result
            failed = True
            result = self._error_result_fn(key, previous, exc)

        now = self._clock()
        with self._condition:
            self._network_polls += 1
            self._cache[key] = result
            self._last_fetch[key] = now
            if failed:
                interval = self.error_retry_interval
            else:
                interval = self._interval_for_key_locked(key, result)
            self._next_due[key] = now + interval
            recipients = [
                (owner, subscription.callback_name)
                for owner, subscription in list(self._subscriptions.items())
                if subscription.key == key
            ]
            self._condition.notify_all()

        # Deliver every successful/error poll, even if the visible score is
        # unchanged. The action's render-key cache prevents redundant deck writes,
        # and this guarantees stale/error flags clear on recovery.
        for owner, callback_name in recipients:
            self._deliver(owner, callback_name, result)

    def _poll_batch(self, keys: set[K]) -> None:
        with self._condition:
            active_keys = self._subscribed_keys_locked()
            target_keys = set(keys) & active_keys
            previous = {key: self._cache.get(key) for key in target_keys}
        if not target_keys:
            return

        batch_failed: Exception | None = None
        try:
            raw_results = dict(self._batch_fetch_fn(set(target_keys)))  # type: ignore[misc]
        except Exception as exc:
            batch_failed = exc
            raw_results = {}

        now = self._clock()
        deliveries: list[tuple[object, str, R]] = []
        with self._condition:
            self._network_polls += 1

            # A league adapter may return more keys than were requested. Cache the
            # extras too; a newly subscribed button can then reuse the same league
            # response without causing another network request.
            if batch_failed is None:
                for result_key, result in raw_results.items():
                    self._cache[result_key] = result
                    self._last_fetch[result_key] = now

            current_active = self._subscribed_keys_locked()
            # A league-wide response can satisfy buttons that subscribed while the
            # request was in flight. Process every currently active key present in
            # the response so startup with many keys still collapses to one fetch.
            process_keys = current_active if batch_failed is None else target_keys & current_active
            for key in process_keys:
                failed = batch_failed is not None or key not in raw_results
                if failed:
                    exc = batch_failed or KeyError(f"Batch result missing key {key!r}")
                    result = self._error_result_fn(key, self._cache.get(key) or previous.get(key), exc)
                    self._cache[key] = result
                    self._last_fetch[key] = now
                    interval = self.error_retry_interval
                else:
                    result = raw_results[key]
                    interval = self._interval_for_key_locked(key, result)

                self._next_due[key] = now + interval
                for owner, subscription in list(self._subscriptions.items()):
                    if subscription.key == key:
                        deliveries.append((owner, subscription.callback_name, result))

            self._condition.notify_all()

        for owner, callback_name, result in deliveries:
            self._deliver(owner, callback_name, result)

    def _interval_for_key_locked(self, key: K, result: R) -> int:
        subscribers = [
            subscription
            for subscription in list(self._subscriptions.values())
            if subscription.key == key
        ]
        if not subscribers:
            return self.offseason_interval

        state = self._classify_fn(result)
        if state == "live":
            return min(subscription.live_interval for subscription in subscribers)
        if state == "offseason":
            return self.offseason_interval
        return min(subscription.idle_interval for subscription in subscribers)

    def _pull_due_time_forward_locked(self, key: K, now: float) -> None:
        """Apply a reduced interval immediately without forcing a network burst."""
        cached = self._cache.get(key)
        last_fetch = self._last_fetch.get(key)
        if cached is None or last_fetch is None:
            self._next_due[key] = min(self._next_due.get(key, now), now)
            return
        interval = self._interval_for_key_locked(key, cached)
        desired_due = last_fetch + interval
        self._next_due[key] = min(self._next_due.get(key, desired_due), desired_due)

    def _subscribed_keys_locked(self) -> set[K]:
        return {subscription.key for subscription in list(self._subscriptions.values())}

    @staticmethod
    def _deliver(owner: object, callback_name: str, result: R) -> None:
        try:
            callback = getattr(owner, callback_name)
            callback(result)
        except ReferenceError:
            return
        except Exception:
            # A broken/removed action must never take down the shared poller.
            return

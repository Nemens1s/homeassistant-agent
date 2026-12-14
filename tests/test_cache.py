import asyncio

import pytest

from app.cache import MISSING, TtlCache


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class Loader:
    def __init__(self, values=None):
        self.calls = 0
        self.values = values

    async def __call__(self):
        self.calls += 1
        if self.values is not None:
            return self.values.pop(0)
        return self.calls


async def test_hit_within_ttl():
    clock = Clock()
    cache = TtlCache(10, clock=clock)
    load = Loader()
    assert await cache.get(load) == 1
    clock.now = 9.9
    assert await cache.get(load) == 1
    assert load.calls == 1


async def test_miss_after_ttl():
    clock = Clock()
    cache = TtlCache(10, clock=clock)
    load = Loader()
    await cache.get(load)
    clock.now = 10.0
    assert await cache.get(load) == 2


async def test_per_call_ttl_overrides_default():
    clock = Clock()
    cache = TtlCache(60, clock=clock)
    load = Loader()
    await cache.get(load)
    clock.now = 5.0
    assert await cache.get(load, ttl=1) == 2


async def test_keys_are_independent():
    cache = TtlCache(10, clock=Clock())
    load = Loader()
    assert await cache.get(load, key="a") == 1
    assert await cache.get(load, key="b") == 2
    assert await cache.get(load, key="a") == 1


async def test_concurrent_misses_share_one_load():
    cache = TtlCache(10, clock=Clock())
    gate = asyncio.Event()
    calls = []

    async def load():
        calls.append(1)
        await gate.wait()
        return "v"

    waiters = asyncio.gather(cache.get(load), cache.get(load), cache.get(load))
    await asyncio.sleep(0)
    gate.set()
    assert await waiters == ["v", "v", "v"]
    assert len(calls) == 1


async def test_raised_failure_is_not_cached():
    cache = TtlCache(10, clock=Clock())
    attempts = []

    async def load():
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("boom")
        return "v"

    with pytest.raises(RuntimeError):
        await cache.get(load)
    assert await cache.get(load) == "v"
    assert len(attempts) == 2


async def test_rejected_value_is_returned_not_cached():
    cache = TtlCache(10, clock=Clock(), is_ok=lambda v: v is not None)
    load = Loader(values=[None, "v"])
    assert await cache.get(load) is None
    assert await cache.get(load) == "v"
    assert load.calls == 2


async def test_stamp_is_taken_after_the_load():
    clock = Clock()
    cache = TtlCache(10, clock=clock)

    async def slow_load():
        clock.now += 8
        return "v"

    await cache.get(slow_load)
    clock.now += 9
    assert cache.peek() == "v"


async def test_caller_timeout_does_not_cancel_the_load():
    cache = TtlCache(10, clock=Clock())
    gate = asyncio.Event()

    async def load():
        await gate.wait()
        return "v"

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(cache.get(load), timeout=0.01)
    gate.set()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert cache.peek() == "v"


async def test_clear_drops_entries_and_in_flight_fill():
    cache = TtlCache(10, clock=Clock())
    gate = asyncio.Event()

    async def load():
        await gate.wait()
        return "v"

    waiter = asyncio.create_task(cache.get(load))
    await asyncio.sleep(0)
    cache.clear()
    gate.set()
    assert await waiter == "v"
    assert cache.last() is MISSING


async def test_last_ignores_age_and_put_stores():
    clock = Clock()
    cache = TtlCache(1, clock=clock)
    assert cache.last() is MISSING
    cache.put("v")
    clock.now = 100
    assert cache.peek() is MISSING
    assert cache.last() == "v"


async def test_cleared_in_flight_load_stays_referenced_until_done():
    cache = TtlCache(10, clock=Clock())
    gate = asyncio.Event()

    async def load():
        await gate.wait()
        return "v"

    waiter = asyncio.create_task(cache.get(load))
    await asyncio.sleep(0)
    cache.clear()
    assert len(cache._orphans) == 1
    gate.set()
    await waiter
    await asyncio.sleep(0)
    assert cache._orphans == set()

"""Token bucket with a fake clock: a burst up to capacity, then the steady rate."""

import pytest

from app.integrations.limits.token_bucket import TokenBucket


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:     # "sleeping" just moves the fake time on
        self.now += seconds


def test_a_full_bucket_allows_a_burst_then_says_how_long_to_wait():
    clock = FakeClock()
    bucket = TokenBucket(rate=0.5, capacity=10, clock=clock)
    assert all(bucket.try_take() == 0 for _ in range(10))     # the burst
    assert bucket.try_take() == pytest.approx(2.0)             # empty: 1 token takes 2 s at 0.5/s


def test_tokens_drip_back_but_never_past_capacity():
    clock = FakeClock()
    bucket = TokenBucket(rate=0.5, capacity=10, clock=clock)
    for _ in range(10):
        bucket.try_take()
    clock.now = 1000                                            # a long quiet time
    assert all(bucket.try_take() == 0 for _ in range(10))      # refilled to 10 ...
    assert bucket.try_take() > 0                                # ... not to 500


async def test_take_waits_its_turn():
    clock = FakeClock()
    bucket = TokenBucket(rate=0.5, capacity=1, clock=clock)
    await bucket.take(sleep=clock.sleep)                        # free
    await bucket.take(sleep=clock.sleep)                        # waits 2 s
    await bucket.take(sleep=clock.sleep)                        # waits 2 s more
    assert clock.now == pytest.approx(4.0)


def test_a_cost_bigger_than_the_bucket_is_refused():
    with pytest.raises(ValueError):
        TokenBucket(rate=1, capacity=5).try_take(cost=6)


def test_take_up_to_takes_what_is_there_or_says_how_long_until_the_least_fits():
    clock = FakeClock()
    bucket = TokenBucket(rate=1, capacity=10, clock=clock)
    assert bucket.try_take_up_to(4) == (4, 0.0)
    assert bucket.try_take_up_to(100) == (6, 0.0)                # only 6 left: take those, don't wait for 100
    assert bucket.try_take_up_to(5, least=3) == (0, 3.0)         # none left: 3 s until 3 have dripped in

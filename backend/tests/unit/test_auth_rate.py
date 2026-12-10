"""Login attempt admission must remain bounded under concurrent requests."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from toss_trading.api.auth import LoginLimiter


def test_atomic_login_attempt_reservation():
    limiter = LoginLimiter()
    barrier = Barrier(20)

    def attempt() -> bool:
        barrier.wait()
        return limiter.reserve_attempt("same-client")

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda _: attempt(), range(20)))
    assert sum(results) == 5

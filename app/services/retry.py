"""One backoff schedule for every network call in app/services: 2 s, 4 s, 8 s, each +/-20% jitter.

Callers run their own single loop over `delays()` and decide per error whether it is retryable;
nothing here swallows an exception.
"""
import random
import time

BASE_DELAYS = (2.0, 4.0, 8.0)
JITTER = 0.20


def delays(rng=random.random):
    """The waits before attempts 2, 3 and 4: [2, 4, 8] seconds, each scaled by a factor in [0.8, 1.2]."""
    return [d * (1 - JITTER + 2 * JITTER * rng()) for d in BASE_DELAYS]


def sleep(seconds):
    # Indirection so tests can patch the wait without patching time.sleep globally.
    time.sleep(seconds)

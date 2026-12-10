import logging
import threading
import time
from contextlib import contextmanager

from .catalog import CATALOGS, SCENARIOS
from .store import Store


def catalog_manifest():
    return {
        "catalogs": [{"id": k, **v} for k, v in CATALOGS.items()],
        "scenarios": SCENARIOS,
        "credits_per_delivered_page": 1,
    }


@contextmanager
def worker(store):
    stop = threading.Event()

    def run():
        while not stop.is_set():
            try:
                store.step()
            except Exception:
                logging.exception(
                    "Worker pass failed. The outstanding lease can be recovered."
                )
            stop.wait(0.3)

    thread = threading.Thread(target=run, name="parcel-worker", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()


def seed(path):
    # Drive the same submission, lease and settlement code over a historical demo clock.
    now = time.time()
    saved = [
        ("cedar", "clean", 123),
        ("fieldwork", "clean", 96),
        ("tilt", "outage", 72),
        ("cedar", "throttled", 48),
        ("tilt", "clean", 26),
        ("fieldwork", "mixed", 8),
        ("fieldwork", "interrupted", 14),
    ]
    for i, (catalog, scenario, minutes_ago) in enumerate(saved):
        moment = [now - minutes_ago * 60]
        store = Store(path, clock=lambda: moment[0])
        job = store.submit(catalog, scenario, f"sample-{i + 1}")["id"]
        for _ in range(100):
            if store.receipt(job)["finished"] is not None:
                break
            store.step(job)
            moment[0] += 0.55

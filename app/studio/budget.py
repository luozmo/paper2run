"""Per-experiment wall time and independent request statistics."""

from contextlib import contextmanager
import threading
import time
import math

DEFAULT_MINUTES = 60


def minutes(value):
    if type(value) is not int or value not in (10, 30, 60, 120, 180):
        raise ValueError("请选择有效的每项实验时限。")
    return value


class ExperimentTimeout(RuntimeError):
    pass


def expired(run):
    return run.deadline is not None and time.monotonic() >= run.deadline


def seconds_left(run, fallback):
    if getattr(run, "deadline", None) is None:
        return fallback
    run.check()
    return max(1, math.ceil(run.deadline - time.monotonic()))


@contextmanager
def experiment(run, limit):
    seconds = minutes(limit) * 60
    deadline = time.monotonic() + seconds
    interrupted = False

    def interrupt():
        nonlocal interrupted
        with run.job.gate:
            if run.deadline is deadline and run.job.current is run:
                interrupted = True
                run.job.gate.notify_all()
                if run.cancel:
                    run.cancel()

    timer = threading.Timer(seconds, interrupt)
    timer.daemon = True
    with run.job.gate:
        run.check()
        run.deadline = deadline
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        with run.job.gate:
            timed_out = interrupted or expired(run)
            run.deadline = None
            run.cancel = None
            run.remote = False
            run.check()
        if timed_out:
            raise ExperimentTimeout(f"已达到本项实验的 {limit} 分钟时限。") from None


def charge(job):
    with job.gate:
        state = job.state
        queue = state.get("queue") or {}
        key = queue.get("current") if queue.get("phase") == "running" else None
        # Historical counts are telemetry only. Never deduct them from a new run.
        updates = {"model_calls": state.get("model_calls", 0) + 1}
        if key:
            counts = dict(state.get("experiment_calls", {}))
            counts[key] = counts.get(key, 0) + 1
            updates["experiment_calls"] = counts
        job.update(**updates)

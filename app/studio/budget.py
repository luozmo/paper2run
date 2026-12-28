"""Bound automatic work for one experiment attempt, never a paper's lifetime."""

EXPERIMENT = 12


class Exhausted(RuntimeError):
    def __init__(self, reason=None):
        super().__init__(reason or "本次未能完成实验准备，已保存尝试记录。")


def available(run):
    return max(0, EXPERIMENT - getattr(run, "attempt_calls", 0))


def charge(job):
    with job.gate:
        state = job.state
        queue = state.get("queue") or {}
        key = queue.get("current") if queue.get("phase") == "running" else None
        # Historical counts are telemetry only. Never deduct them from a new run.
        updates = {"model_calls": state.get("model_calls", 0) + 1}
        if key:
            if not available(job.current):
                raise Exhausted()
            job.current.attempt_calls += 1
            counts = dict(state.get("experiment_calls", {}))
            counts[key] = counts.get(key, 0) + 1
            updates["experiment_calls"] = counts
        job.update(**updates)

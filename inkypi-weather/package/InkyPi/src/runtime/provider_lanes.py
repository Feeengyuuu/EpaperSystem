"""Run a few independent source fetches at once inside one refresh command.

Each lane is the whole sequential conversation with one source. Lanes share the command's
task context, so a cancellation or a spent deadline ends each of them at its next request,
and the call returns only when every worker has finished: no thread outlives the command.
"""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

from runtime.long_task_executor import current_task_context
from runtime.refresh_contracts import TaskCancelled


def run_provider_lanes(lanes, max_workers):
    """The lanes' results in the order given. They are also started in that order, so put the
    slowest first. A cancellation wins over other errors; otherwise the first lane's error is raised."""
    lanes = list(lanes)
    if len(lanes) < 2 or max_workers < 2:
        return [lane() for lane in lanes]

    def run(lane):
        context = current_task_context()
        if context is not None:
            context.raise_if_cancelled()
        return lane()

    futures = []
    executor = ThreadPoolExecutor(max_workers=min(max_workers, len(lanes)), thread_name_prefix="inkypi-provider-lane")
    try:
        # Every worker needs its own copy: one context cannot be entered by two threads.
        futures = [executor.submit(copy_context().run, run, lane) for lane in lanes]
    finally:
        executor.shutdown(wait=True)
    errors = [error for error in (future.exception() for future in futures) if error is not None]
    for error in errors:
        if isinstance(error, TaskCancelled):
            raise error
    if errors:
        raise errors[0]
    return [future.result() for future in futures]

"""Optional progress callbacks for synchronous work, local to the calling context."""
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event, Lock


_callbacks = ContextVar('task_feedback_callbacks', default=None)
_control = ContextVar('workbench_task_control', default=None)


class TaskCancelled(Exception):
    """The user cancelled the operation before its next commit."""


class TaskControl:
    def __init__(self):
        self.stopped = Event()
        self._lock = Lock()
        self.committed = False

    def cancel(self):
        with self._lock:
            if self.committed:
                return False
            self.stopped.set()
            return True

    def check(self):
        if self.stopped.is_set():
            raise TaskCancelled('已取消当前任务。')

    def begin_commit(self):
        with self._lock:
            self.check()
            self.committed = True

    @contextmanager
    def active(self):
        token = _control.set(self)
        try:
            self.check()
            yield
        finally:
            _control.reset(token)


def current_control():
    return _control.get()


def check_stop():
    control = _control.get()
    if control:
        control.check()


def begin_commit():
    control = _control.get()
    if control:
        control.begin_commit()


def _process_work(send, work, args):
    try:
        send.send((True, work(*args)))
    except Exception as exc:
        send.send((False, str(exc)))
    finally:
        send.close()


def stop_process(process):
    if process.pid is None:
        return
    if process.is_alive():
        process.terminate()
    process.join(1)
    if process.is_alive():
        process.kill()
        process.join()
    process.close()


def interruptible_call(work, *args):
    """Run a blocking native call in a local process owned by the active task."""
    import multiprocessing
    control = _control.get()
    if control is None:
        return work(*args)
    control.check()
    ctx = multiprocessing.get_context('spawn')
    receive, send = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_process_work, args=(send, work, args), daemon=True)
    try:
        process.start()
        send.close()
        while not receive.poll(.04):
            progress_checkpoint()
        control.check()
        success, value = receive.recv()
        if not success:
            raise RuntimeError(value)
        return value
    finally:
        send.close()
        receive.close()
        stop_process(process)


@contextmanager
def task_feedback(repaint, run_data):
    token = _callbacks.set((repaint, run_data))
    try:
        yield
    finally:
        _callbacks.reset(token)


def progress_checkpoint():
    callbacks = _callbacks.get()
    if callbacks is not None and callbacks[0]:
        callbacks[0]()
    check_stop()


def data_step(work, *args, **kwargs):
    """A detached I/O or computation step, safe to run away from the caller."""
    callbacks = _callbacks.get()
    check_stop()
    if callbacks is not None and callbacks[1]:
        return callbacks[1](work, *args, **kwargs)
    return work(*args, **kwargs)

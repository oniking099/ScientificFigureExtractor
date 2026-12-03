"""Keep one warm OCR model per workbench, with interruptible native inference."""
import multiprocessing
from threading import Lock

from app.core.task_feedback import TaskCancelled, check_stop, progress_checkpoint, stop_process


def _serve(pipe, compute_settings, ocr_settings):
    try:
        pipe.send('ready')
        image, page_no = pipe.recv()
        from app.core.compute_manager import ComputeManager
        from app.ocr.ocr_engine import get_ocr_engine
        engine = get_ocr_engine(ComputeManager(**compute_settings), ocr_settings)
        while True:
            try:
                result = engine.process_page(image, page_no)
                pipe.send((True, result))
            except Exception as exc:
                pipe.send((False, str(exc)))
            image, page_no = pipe.recv()
    except (EOFError, BrokenPipeError):
        pass
    finally:
        pipe.close()


class WorkbenchOCR:
    def __init__(self, compute_settings, ocr_settings):
        self._compute = compute_settings
        self._settings = ocr_settings
        self._lock = Lock()
        self._process = self._pipe = None

    def _start(self):
        ctx = multiprocessing.get_context('spawn')
        self._pipe, child = ctx.Pipe()
        self._process = ctx.Process(target=_serve, args=(child, self._compute, self._settings), daemon=True)
        try:
            self._process.start()
        finally:
            child.close()
        while not self._pipe.poll(.04):
            progress_checkpoint()
        self._pipe.recv()

    def process_page(self, image, page_no):
        while not self._lock.acquire(timeout=.04):
            progress_checkpoint()
        try:
            check_stop()
            if self._process is None:
                self._start()
            self._pipe.send((image, page_no))
            while not self._pipe.poll(.04):
                progress_checkpoint()
                if not self._process.is_alive():
                    raise EOFError('文字识别进程已退出。')
            check_stop()
            ok, result = self._pipe.recv()
            if not ok:
                raise RuntimeError(result)
            return result
        except (TaskCancelled, OSError, EOFError):
            if self._pipe is not None:
                self._pipe.close()
            if self._process is not None:
                stop_process(self._process)
            self._process = self._pipe = None
            raise
        finally:
            self._lock.release()

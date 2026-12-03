"""Keep delayed GUI-thread commits attached to the gesture that started them."""
from contextlib import contextmanager, nullcontext


class PendingEdit:
    def __init__(self, project, action, *, followup=False, cancel=None):
        self.project = project
        self.session = getattr(project, '_session_undo', None)
        tracked = self.session is not None and (not followup or self.session.in_action)
        self.token = self.session.reserve(action, cancel=cancel, followup=followup) if tracked else None

    def capture(self):
        if self.session is None:
            return nullcontext()
        if getattr(self.project, '_session_undo', None) is not self.session:
            raise ValueError('此工程的编辑会话已关闭，无法应用迟到结果。')
        return self.session.capture(self.token) if self.token is not None else self.session.independent()

    def finish(self):
        if self.session and self.session.is_live(self.token):
            self.session.finish(self.token)

    @contextmanager
    def completing(self):
        """A cancelled or closed session must never apply a late result."""
        if self.session is not None and (
                getattr(self.project, '_session_undo', None) is not self.session
                or self.token is not None and not self.session.is_live(self.token)):
            yield False
            return
        try:
            with self.capture():
                yield True
        finally:
            self.finish()

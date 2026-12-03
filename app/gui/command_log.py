"""Correlate a workbench command with its terminal result and any saved edit."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import logging
from uuid import uuid4


_current = ContextVar('sfe_ui_command', default=None)
logger = logging.getLogger('sfe.gui.command')


def command_id():
    return _current.get()


def selection_edit(action):
    """Attach row/field scope to the actual edit; cancellations stay out of undo."""
    from app.workbench.history import project_for, transaction
    def decorate(method):
        @wraps(method)
        def wrapped(page,*args):
            panel, target = page._panel, page._target
            if panel is None or target is None:
                return method(page,*args)
            indexes = page.table.selectedIndexes()
            fields = dict(target_id=target.target_id,panel_id=panel.panel_id,
                          selection=args[0] if args else 'cells',
                          rows=sorted({i.row()+1 for i in indexes}),
                          columns=sorted({i.column()+1 for i in indexes}))
            if len(args)>1:
                fields['selected_positions'] = list(args[1])
            project = project_for(page)
            with command(action,**fields) as report:
                fields['operation_id']=command_id()
                with transaction(project,action,'human',fields):
                    result=method(page,*args)
                if project and project.operation_history['events']:
                    last=project.operation_history['events'][-1]
                    if last['details'].get('operation_id')==fields['operation_id']:
                        report['outcome']='applied'
                return result
        return wrapped
    return decorate


@contextmanager
def command(action, **fields):
    identity = uuid4().hex
    token = _current.set(identity)
    result = {'outcome':'unchanged'}
    logger.info('%s request id=%s %s',action,identity,fields)
    try:
        yield result
    except Exception as exc:
        result.update(outcome='error',error=type(exc).__name__)
        raise
    finally:
        logger.info('%s result id=%s %s',action,identity,result)
        _current.reset(token)

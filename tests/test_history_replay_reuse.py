"""Reusing an already verified journal tail must only remove repeated work, never change what is recorded.

The archived project below carries a real journal; every check runs on a fresh copy of it.
"""
import copy
import uuid
from pathlib import Path

import pytest

from app.workbench import history
from app.workbench.history import transaction, verify_history
from app.workbench.models import WorkbenchProject
from app.workbench.project_store import load_project, save_project
from app.workbench.session_undo import SessionUndo

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = (ROOT / '测试产物/开发回归/20261121_01_子图隔离自动保存/原始工程'
           / '2026-2 Longxin He et al.2025.sfeproj')


class _FixedClock:
    @staticmethod
    def time():
        return 1700000000.0


class _SequentialIds:
    def __init__(self):
        self.count = 0

    def uuid4(self):
        self.count += 1
        return uuid.UUID(int=self.count)


@pytest.fixture
def deterministic(monkeypatch):
    """A fixed clock and sequential ids, so event hashes of two code paths can be compared."""
    ids = _SequentialIds()
    monkeypatch.setattr(history, 'time', _FixedClock)
    monkeypatch.setattr(history, 'uuid', ids)
    return ids


@pytest.fixture
def replays(monkeypatch):
    """Every full or partial replay requested through the history module."""
    calls = []
    real = history.replay_history

    def counted(*args, **kwargs):
        calls.append(kwargs.get('through', args[1] if len(args) > 1 else None))
        return real(*args, **kwargs)

    monkeypatch.setattr(history, 'replay_history', counted)
    return calls


def opened(folder):
    if not ARCHIVE.is_file():
        pytest.skip(f'archived project missing: {ARCHIVE}')
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'copy.sfeproj'
    path.write_bytes(ARCHIVE.read_bytes())
    project = load_project(path)
    SessionUndo(project, dict, lambda: None)
    return project


def snapshot_of(project):
    """The frozen copy a save works on, built the way the GUI builds it."""
    snapshot = WorkbenchProject.from_dict(copy.deepcopy(project.to_dict()))
    snapshot.source_document_bytes = project.source_document_bytes
    snapshot.rendered_pdf_bytes = project.rendered_pdf_bytes
    return snapshot


def edit(project, value):
    with transaction(project, 'probe.edit', 'human', {'value': value}):
        project.view_state['probe'] = value


def recorded(project, start):
    return [{key: item for key, item in event.items() if key not in ('at', 'event_id')}
            for event in project.operation_history['events'][start:]]


# ---------------------------------------------------------------- T1: no repeated replay

def test_opening_verifies_the_journal_once_and_the_next_edit_does_not_replay(tmp_path, replays, deterministic):
    project = opened(tmp_path)
    opening = len(replays)
    edit(project, 1)
    assert opening == 1, f'opening replayed the journal {opening} times'
    assert len(replays) == opening, 'the first edit after opening must not replay the journal again'
    verify_history(project)


def test_saving_without_new_events_replays_once(tmp_path, replays, deterministic):
    project = opened(tmp_path)
    before = len(project.operation_history['events'])
    replays.clear()
    save_project(snapshot_of(project), tmp_path / 'saved.sfeproj')
    added = len(project.operation_history['events']) - before
    assert len(replays) == 1 + int(added > 0), (
        f'saving replayed {len(replays)} times for {added} new event(s); '
        'the journal is verified before and after adding events, never twice for the same events')


def test_first_edit_after_adopting_a_saved_journal_does_not_replay(tmp_path, replays, deterministic):
    project = opened(tmp_path)
    snapshot = snapshot_of(project)
    save_project(snapshot, tmp_path / 'saved.sfeproj')
    history.adopt_history_tail(project, snapshot)  # what autosave and manual save do once the file is written
    replays.clear()
    edit(project, 1)
    assert replays == [], f'the first edit after a save replayed the journal {len(replays)} time(s)'
    verify_history(project)


def test_reusing_the_verified_tail_records_exactly_what_a_replay_records(tmp_path, replays, deterministic):
    saved = tmp_path / 'saved.sfeproj'

    deterministic.count = 0
    reused = opened(tmp_path / 'a')
    snapshot = snapshot_of(reused)
    save_project(snapshot, saved)
    history.adopt_history_tail(reused, snapshot)
    start = len(reused.operation_history['events'])
    replays.clear()
    edit(reused, 7)
    reused_replays, reused_events = len(replays), recorded(reused, start)

    deterministic.count = 0
    forced = opened(tmp_path / 'b')
    snapshot = snapshot_of(forced)
    save_project(snapshot, saved)
    forced.operation_history = snapshot.operation_history  # the earlier adoption: forget any remembered tail
    forced._history_count = -1
    start = len(forced.operation_history['events'])
    replays.clear()
    edit(forced, 7)
    forced_replays, forced_events = len(replays), recorded(forced, start)

    assert forced_replays == 1 and reused_replays == 0
    assert reused_events == forced_events


# ---------------------------------------------------------------- the checks themselves stay as strict

@pytest.mark.parametrize('field,value', [
    ('event_sha256', 'broken'), ('before_sha256', 'broken'), ('after_sha256', 'broken'), ('seq', 99)])
def test_tampered_events_are_still_rejected(tmp_path, field, value):
    project = opened(tmp_path)
    events = project.operation_history['events']
    assert len(events) > 4
    events[3][field] = value
    with pytest.raises(ValueError):
        verify_history(project)


def test_tampered_change_is_still_rejected(tmp_path):
    project = opened(tmp_path)
    events = [event for event in project.operation_history['events'] if event['changes']]
    assert events
    events[0]['changes'][0]['after'] = 'tampered'
    with pytest.raises(ValueError):
        verify_history(project)


def test_state_that_drifted_from_the_journal_is_still_rejected(tmp_path):
    project = opened(tmp_path)
    edit(project, 1)
    project.view_state['probe'] = 999  # changed without a checkpoint
    with pytest.raises(ValueError):
        verify_history(project)

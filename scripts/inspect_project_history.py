"""Read the self-contained saved record without running OCR, an engine or a model."""
from __future__ import annotations
import argparse
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.workbench.history import replay_history, state_of, verify_history
from app.workbench.models import WorkbenchProject


def inspect(path: Path, through=None):
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read('manifest.json'))
        project = WorkbenchProject.from_dict(manifest)
        source = manifest.get('_source', {})
        entry = source.get('entry')
        if not entry or entry not in archive.namelist():
            raise ValueError('缺少工程内原文，不能通过自包含核验')
        project.source_document_bytes = archive.read(entry)
        import hashlib
        actual = hashlib.sha256(project.source_document_bytes).hexdigest()
        if actual != source.get('sha256') or len(project.source_document_bytes) != source.get('size'):
            raise ValueError('工程内原文内容校验失败')
    if not project.operation_history:
        raise ValueError('该旧工程没有操作历史；只能读取最终状态，不能补造历史')
    verification = verify_history(project)
    state = replay_history(project.operation_history, through)
    rows = []
    for target in state['targets']:
        for panel in target['panels']:
            for series in panel['series']:
                for point in series['points']:
                    rows.append({'target_id': target['target_id'], 'page': target['page_no'],
                                 'panel_id': panel['panel_id'], 'series_id': series['series_id'],
                                 'axis_group_id': series['axis_group_id'], **point})
    events = project.operation_history['events']
    return {'verification': verification, 'source_document_name': state['source_document_name'],
            'through': len(events) if through is None else through,
            'point_count': len(rows), 'points': rows, 'state': state,
            'events': [{key: event[key] for key in ('seq', 'at', 'action', 'actor', 'details', 'changes')}
                       for event in events[:through] if through is not None] if through is not None else
                      [{key: event[key] for key in ('seq', 'at', 'action', 'actor', 'details', 'changes')}
                       for event in events]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', type=Path)
    parser.add_argument('--step', type=int, help='重放至指定操作序号；0为初始基线')
    parser.add_argument('--output', type=Path, help='开发侧报告路径；不改变工程')
    args = parser.parse_args()
    try:
        report = inspect(args.project, args.step)
        text = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text, encoding='utf8')
            print(json.dumps({'valid': True, 'events': report['verification']['events'],
                              'point_count': report['point_count'], 'report': str(args.output)}, ensure_ascii=False))
        else:
            print(text)
        return 0
    except (ValueError, OSError, KeyError, zipfile.BadZipFile) as exc:
        print(f'工程追溯核验失败：{exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

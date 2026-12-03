"""The manual-workflow runner must fail closed on incomplete evidence."""
from pathlib import Path
import subprocess
import sys
import pytest

from scripts import validate_manual_workflow as gate


def report(tmp_path, body):
    path = tmp_path / 'results.xml'
    path.write_text(f'<testsuites><testsuite>{body}</testsuite></testsuites>', encoding='utf-8')
    return path


@pytest.mark.parametrize('body,rc', [('', 0), ('<testcase><skipped/></testcase>', 0),
    ('<testcase><failure/></testcase>', 0), ('<testcase/>', 1),
    ('<testcase><error/></testcase>', 1)])
def test_green_rejects_empty_skipped_failed_or_inconsistent_report(tmp_path, body, rc):
    with pytest.raises(gate.ValidationError):
        gate.check_pytest(report(tmp_path, body), rc)


def test_red_requires_assertion_failure_and_preserves_skipped_ids(tmp_path):
    path = report(tmp_path, '<testcase classname="a" name="b"><failure message="AssertionError">'
                           'AssertionError: missing mode</failure></testcase>')
    assert gate.check_pytest(path, 1, red=True)['failed'] == 1
    path = report(tmp_path, '<testcase><failure message="assert 0 == 1">'
                           'E   assert 0 == 1</failure></testcase>')
    assert gate.check_pytest(path, 1, red=True)['failed'] == 1
    with pytest.raises(gate.ValidationError):
        gate.check_pytest(path, 2, red=True)
    for failure in ('ImportError: missing module', 'AttributeError: missing method'):
        path = report(tmp_path, f'<testcase><failure message="{failure}"/></testcase>')
        with pytest.raises(gate.ValidationError):
            gate.check_pytest(path, 1, red=True)
    path = report(tmp_path, '<testcase classname="a" name="pass"/>'
                           '<testcase classname="a" name="skip"><skipped message="offline"/></testcase>')
    assert gate.check_pytest(path, 0)['skipped'] == ['a::skip']


def test_missing_artifacts_rejected(tmp_path):
    with pytest.raises(gate.ValidationError):
        gate.check_pytest(tmp_path / 'missing.xml', 0)
    with pytest.raises(gate.ValidationError):
        gate.read_radar(tmp_path / 'missing.json')


def test_probe_exit_zero_does_not_hide_failure_or_missing_case():
    good = dict.fromkeys((*gate.LOCAL_PROBES, *gate.PLACEHOLDER_PROBES), 'PASS')
    good.update(dict.fromkeys(gate.ONLINE_PROBES, 'SKIP'))
    assert gate.check_probes('汇总: ' + repr(good), 0) == {
        **good, **dict.fromkeys(gate.PLACEHOLDER_PROBES, 'PLACEHOLDER')}
    for bad in ({**good, 'p7': 'FAIL'}, {k:v for k,v in good.items() if k != 'lyu'},
                {**good, 'jothi_p13_vlm': 'PASS'}):
        with pytest.raises(gate.ValidationError):
            gate.check_probes('汇总: ' + repr(bad), 0)


@pytest.mark.parametrize('case,prefix', [('f2','F1/F2 PASS:'),('p7','p7 PASS:')])
def test_real_probe_requires_its_actual_assertions_to_finish(case,prefix):
    assert gate.check_audit_probe(prefix+' actual result', 0, case) == 'PASS'
    with pytest.raises(gate.ValidationError):
        gate.check_audit_probe('Offline audit regressions PASS', 0, case)
    with pytest.raises(gate.ValidationError):
        gate.check_audit_probe(prefix+' result', 1, case)


def radar():
    return {'cases': 520, 'engine_fail': 0, **dict.fromkeys(gate.METRICS, .5),
            'by_dim': {'plot': {'bar': {'n':520, 'panel':.5, 'axis':.5, 'point':.5}}}}


@pytest.mark.parametrize('key,value', [('cases', 519), ('point_recall', float('nan')),
    ('axis_detect', -1), ('engine_fail', .5)])
def test_invalid_radar_rejected(key, value):
    data = radar(); data[key] = value
    with pytest.raises(gate.ValidationError):
        gate.check_radar(data)


def test_even_small_declines_and_dimension_loss_block():
    before = radar()
    after = radar(); after['point_recall'] = .499
    with pytest.raises(gate.ValidationError, match='point_recall'):
        gate.compare_radar(before, after)
    after = radar(); after['by_dim']['plot']['bar']['point'] = .49
    with pytest.raises(gate.ValidationError, match='bar'):
        gate.compare_radar(before, after)
    after = radar(); after['by_dim'] = {}
    with pytest.raises(gate.ValidationError):
        gate.compare_radar(before, after)


def test_input_inventory_requires_exact_pairs(tmp_path):
    (tmp_path / 'case_a.json').write_text('{}')
    with pytest.raises(gate.ValidationError):
        gate.check_inputs(tmp_path, expected=1)
    (tmp_path / 'case_a.pdf').write_bytes(b'pdf')
    assert len(gate.check_inputs(tmp_path, expected=1)) == 2
    with pytest.raises(gate.ValidationError):
        gate.check_inputs(tmp_path, expected=520)


def test_runtime_supports_image_fixtures_and_atomic_replace(tmp_path, monkeypatch):
    monkeypatch.setattr(gate, 'ROOT', tmp_path)
    env, temp_root = gate.runtime_environment('runtime_probe')
    result = subprocess.run([sys.executable, '-B', '-c', '''
from pathlib import Path
import tempfile, cv2, numpy as np
folder = Path(tempfile.mkdtemp())
image = folder / 'image.png'
assert cv2.imwrite(str(image), np.zeros((4,4,3), dtype=np.uint8))
assert image.is_file()
original = folder / 'project.sfeproj'
original.write_bytes(b'old')
replacement = folder / 'project.tmp'
replacement.write_bytes(b'new')
replacement.replace(original)
assert original.read_bytes() == b'new'
print('中文输出')
'''], env=env, capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == '中文输出'

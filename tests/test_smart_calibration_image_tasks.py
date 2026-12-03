"""Two offline checks for the isolated prompt experiment, not VLM accuracy."""
import base64
import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
BATCH = ROOT / '测试产物/问题分析/20261107_智能定标四场景重写'
PREVIOUS = ROOT / '测试产物/问题分析/20261107_真实工程Prompt逐段实测'


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    import socket

    def forbidden(*args, **kwargs):
        raise AssertionError('Offline protocol checks must not use the network')

    monkeypatch.setattr(socket.socket, 'connect', forbidden)


def runner():
    path = BATCH / 'run_prompt_cases.py'
    assert path.exists(), 'The isolated prompt request adapter has not been implemented'
    spec = importlib.util.spec_from_file_location('isolated_prompt_cases', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_complete_boxed_image_request():
    module = runner()
    spec_path = BATCH / '准备请求/structure/工程2/request.json'
    body = module.build_body(spec_path)
    assert body['model'] == 'deepseek-flash'
    system = body['messages'][0]['content']
    assert system == (BATCH / '提示词/00_定标任务说明.md').read_text(encoding='utf-8')
    parts = body['messages'][1]['content']
    images = [part for part in parts if part['type'] == 'image_url']
    assert len(images) == 1
    actual_image = base64.b64decode(images[0]['image_url']['url'].split(',', 1)[1])
    assert actual_image == (BATCH / '输入/工程2/原始框选图.png').read_bytes()
    assert actual_image == (PREVIOUS / '输入/工程2/原始框选图.png').read_bytes()
    text = '\n'.join(part['text'] for part in parts if part['type'] == 'text')
    assert '1967' in text and '1328' in text
    assert '共享类别文字' in text
    assert not any(old in system + text for old in (
        'structured OCR', 'candidate_digest', 'model_params', 'review_state',
        'confidence', 'target_id', 'unit_id', 'R²', '100个点',
    ))


def test_model_observations_and_completion_are_preserved():
    module = runner()
    visual_file = PREVIOUS / '真实调用结果/工程4/03_反投影视觉复核/response_body.txt'
    raw = json.loads(visual_file.read_text(encoding='utf-8'))
    parsed = module.parse_response(raw)
    assert parsed['complete'] is True  # Completeness only; this visual answer was wrong.
    assert parsed['content'] == raw['choices'][0]['message']['content']
    original = json.loads(parsed['content'].strip().removeprefix('```json').removesuffix('```').strip())
    assert parsed['observation'] == original
    assert parsed['observation']['axes']
    assert parsed['usage'] == raw['usage']
    text_file = PREVIOUS / '真实调用结果/工程4/04_文字审核/response_body.txt'
    incomplete = module.parse_response(json.loads(text_file.read_text(encoding='utf-8')))
    assert incomplete['complete'] is False
    assert incomplete['finish_reason'] == 'length'
    assert incomplete['observation'] is None

"""Bounded, cancellable transport used only by manual intelligent calibration."""
import base64
import hashlib
import json
import multiprocessing
import re
import time
import uuid
from pathlib import Path
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import urlsplit


_trace_directory = ContextVar('smart_calibration_trace', default=None)
_trace_root = Path(__file__).resolve().parents[2] / '.tmp' / 'smart_calibration' / 'requests'


@contextmanager
def request_trace(request_id, directory=None):
    name = re.sub(r'[^\w.-]', '_', str(request_id))[:100]
    folder = Path(directory or _trace_root) / (name + '-' + uuid.uuid4().hex[:12])
    folder.mkdir(parents=True, exist_ok=False)
    token = _trace_directory.set(folder)
    try:
        yield folder
    finally:
        _trace_directory.reset(token)


def trace_snapshot(stage, data):
    folder = _trace_directory.get()
    if folder is not None:
        name = re.sub(r'[^\w.-]', '_', stage)[:100] + '-' + uuid.uuid4().hex[:8]
        (folder / (name + '.json')).write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding='utf-8')


def configuration_error(config, *, vision=True, require_enabled=True):
    """Local-only checks for the dedicated manual calibration transport."""
    label = '视觉模型' if vision else '文字审核模型'
    if not isinstance(config, dict) or (require_enabled and not config.get('enabled')):
        return f'请在顶部“智能辅助设置”中启用并配置{label}，未清空数据。'
    if vision and (config.get('supports_vision') is False or config.get('supports_images') is False):
        return '当前模型不支持图像，请更换视觉模型，未清空数据。'
    for field, name in (('base_url', '服务地址'), ('model', '模型名称'), ('api_key', 'API Key')):
        value = config.get(field)
        if not isinstance(value, str) or not value.strip():
            return f'{label}缺少{name}，请在顶部“智能辅助设置”中补全，未清空数据。'
    try:
        url = urlsplit(config['base_url'].strip())
        valid = (url.scheme in ('http', 'https') and bool(url.hostname)
                 and url.username is None and url.password is None
                 and not url.query and not url.fragment)
        url.port  # Reject malformed local configuration before a destructive reset.
    except ValueError:
        valid = False
    if not valid:
        return f'{label}服务地址无效，请填写完整HTTP或HTTPS地址，未清空数据。'
    return ''


def _worker(connection, config, payload):
    import requests
    session = requests.Session()
    session.trust_env = False
    session.mount('https://', requests.adapters.HTTPAdapter(max_retries=0))
    session.mount('http://', requests.adapters.HTTPAdapter(max_retries=0))
    try:
        endpoint = str(config.get('base_url', '')).strip().rstrip('/')
        if not endpoint.endswith('/chat/completions'):
            endpoint += '/chat/completions'
        response = session.post(endpoint, json=payload, headers={
            'Authorization': 'Bearer ' + str(config.get('api_key', '')),
            'Content-Type': 'application/json'}, timeout=(10, 140), allow_redirects=False)
        result = dict(http_status=response.status_code, raw_response=response.text)
        if response.status_code != 200:
            result['error'] = f'视觉服务返回HTTP {response.status_code}，本次未重试。'
        else:
            try:
                result['response'] = response.json()
            except ValueError:
                result['error'] = '服务未返回有效JSON，未采用且未重试。'
        connection.send(result)
    except Exception as exc:
        connection.send(dict(error='视觉请求未完整返回（' + type(exc).__name__ + '），本次未重试。'))
    finally:
        session.close()
        connection.close()


def request_json(config, prompt, image_png, cancelled, record=None):
    """Match the tested Flash request; never use the ordinary global prompt."""
    if cancelled():
        raise ValueError('任务已取消。')
    reason = configuration_error(config, vision=bool(image_png), require_enabled=False)
    if reason:
        raise ValueError(reason)
    content = [dict(type='text', text=prompt)]
    for png in image_png:
        content.append(dict(type='image_url', image_url=dict(
            url='data:image/png;base64,' + base64.b64encode(png).decode('ascii'), detail='original')))
    record = record if record is not None else {}
    token_limit = 24576 if record.get('stage') == 'visual_review' else 16384
    payload = dict(model=config['model'], thinking=dict(type='enabled'), reasoning_effort='low',
                   max_tokens=token_limit, stream=False, messages=[dict(role='user', content=content)])
    folder = Path(_trace_directory.get() or _trace_root) / uuid.uuid4().hex
    folder.mkdir(parents=True, exist_ok=False)
    secret = str(config.get('api_key', ''))
    def write(name, data):
        text = json.dumps(data, ensure_ascii=False, indent=2, default=str)
        if secret:
            text = text.replace(secret, '[REDACTED]')
        (folder / name).write_text(text, encoding='utf-8')
    record.update(status='prepared', trace_dir=str(folder), model=config['model'],
                  prompt_sha256=hashlib.sha256(prompt.encode('utf-8')).hexdigest(),
                  image_sha256=[hashlib.sha256(png).hexdigest() for png in image_png],
                  thinking='enabled', reasoning_effort='low', max_tokens=token_limit, retries=0)
    write('request.json', dict(base_url=config['base_url'].strip(), payload=payload))
    for index, png in enumerate(image_png, 1):
        (folder / f'image_{index}.png').write_bytes(png)
    context = multiprocessing.get_context('spawn')
    receive, send = context.Pipe(duplex=False)
    process = context.Process(target=_worker, args=(send, dict(config), payload), daemon=True)
    started = time.monotonic()
    try:
        record.update(status='starting', phase='启动本地请求子进程')
        write('record.json', record)
        process.start()
        record['status'] = 'running'
        record.update(phase='等待模型服务返回', worker_pid=process.pid)
        write('record.json', record)
        send.close()
        while True:
            if cancelled():
                record['status'] = 'cancelled'
                raise ValueError('任务已取消。')
            if time.monotonic() - started >= 150:
                record['status'] = 'deadline'
                raise ValueError('视觉请求超过150秒，已停止且未重试。')
            if receive.poll(.1):
                try:
                    result = receive.recv()
                except EOFError as exc:
                    raise ValueError('视觉请求进程未返回完整结果。') from exc
                break
            if not process.is_alive():
                raise ValueError('视觉请求进程提前结束。')
        write('response.json', result)
        record['http_status'] = result.get('http_status')
        if result.get('error'):
            raise ValueError(result['error'])
        response = result.get('response') or {}
        choices = response.get('choices') or []
        choice = choices[0] if choices else {}
        answer = (choice.get('message') or {}).get('content') or ''
        record['finish_reason'] = choice.get('finish_reason')
        record['usage'] = response.get('usage')
        if choice.get('finish_reason') != 'stop' or not isinstance(answer, str) or not answer.strip():
            raise ValueError('模型最终回答为空或被截断，未采用定标。')
        text = re.sub(r'^\s*```(?:json)?\s*', '', answer)
        text = re.sub(r'\s*```\s*$', '', text)
        try:
            data = json.loads(text)
        except (TypeError, ValueError) as exc:
            raise ValueError('模型最终回答不符合定标协议，未采用。') from exc
        if not isinstance(data, dict):
            raise ValueError('模型最终回答必须为定标对象。')
        record.update(status='completed', model=str(response.get('model', config['model'])), answer=data)
        return data
    except Exception as exc:
        if record['status'] not in ('cancelled', 'deadline'):
            record['status'] = 'failed'
        record['error'] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
        raise
    finally:
        send.close()
        receive.close()
        if process.pid is not None:
            if process.is_alive():
                process.terminate()
            process.join(timeout=2)
            if process.is_alive():
                process.kill()
                process.join(timeout=2)
        record['elapsed_seconds'] = time.monotonic() - started
        write('record.json', record)


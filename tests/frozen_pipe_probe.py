"""Exercise the real frozen spawn entry using only a local pipe; no HTTP target."""
from pathlib import Path
import sys, json, multiprocessing

if __name__ == '__main__':
    executable = Path(sys.argv[1]).resolve()
    multiprocessing.set_executable(str(executable))
    context = multiprocessing.get_context('spawn')
    reader, writer = context.Pipe(duplex=False)
    payload = {'probe': 'local-pipe-only', 'data': 'x' * 131072}
    # Windows frozen spawn must use --multiprocessing-fork, exactly like the EXE.
    sys.frozen = True
    process = context.Process(target=writer.send, args=(payload,), daemon=True)
    try:
        process.start()
        writer.close()
        if not reader.poll(8):
            raise RuntimeError('Frozen worker did not deliver the local pipe payload')
        actual = reader.recv()
        assert actual == payload
        process.join(8)
        assert process.exitcode == 0, process.exitcode
        print(json.dumps({'offline_frozen_spawn': True, 'bytes': len(actual['data']), 'exit_code': process.exitcode}))
    finally:
        writer.close()
        reader.close()
        if process.pid is not None and process.is_alive():
            process.terminate()
            process.join(3)

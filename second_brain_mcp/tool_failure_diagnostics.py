"""Stable error categories and stack identities without exception contents."""
import hashlib
from pathlib import Path
from typing import Any


def failure_diagnostics(exc: Exception, stage: str, public_error: str) -> dict[str, Any]:
    code = {'input_validation': 'invalid_arguments',
            'output_validation': 'invalid_output'}.get(stage, 'execution_error')
    if stage == 'handler' and public_error.startswith('invalid tool arguments:'):
        code = 'invalid_arguments'
    frames = []
    tb = exc.__traceback__
    while tb is not None:
        frame = tb.tb_frame
        frames.append(f'{Path(frame.f_code.co_filename).name}:{frame.f_code.co_name}:{tb.tb_lineno}')
        tb = tb.tb_next
    return {'error_code': code, 'failure_stage': stage, 'error_type': type(exc).__name__,
            'error_fingerprint': hashlib.sha256('\n'.join(frames).encode()).hexdigest()}

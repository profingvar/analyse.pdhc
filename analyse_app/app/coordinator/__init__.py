"""The coordinator: spec signing, fan-out, merge, disclosure, audit."""
from .dispatch import (
    NoSourcesAnswered, ResultLeak, run_configured, run_distributed,
)
from .merge import RunResult, SourceStatus, combine
from .signing import SignatureError, sign, verify

__all__ = ["sign", "verify", "SignatureError", "combine", "RunResult",
           "SourceStatus", "run_distributed", "run_configured", "NoSourcesAnswered",
           "ResultLeak"]

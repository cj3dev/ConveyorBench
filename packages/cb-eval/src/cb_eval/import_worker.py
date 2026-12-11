"""Internal one-shot import worker; never executes submission code."""

import datetime
import json
import os
import resource
import sys

from .importer import (
    IMPORT_MEMORY_BYTES,
    IMPORT_RESULT_BYTES,
    SubmissionRejected,
    _import_submission_unlimited,
)


def main() -> int:
    # Fail closed if limits cannot be installed. No preexec_fn in threaded parents.
    resource.setrlimit(resource.RLIMIT_AS, (IMPORT_MEMORY_BYTES, IMPORT_MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    resource.setrlimit(resource.RLIMIT_FSIZE, (IMPORT_RESULT_BYTES, IMPORT_RESULT_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        value = _import_submission_unlimited(sys.argv[1], sys.argv[2])
        temporal = []

        def encode(part, path):
            if isinstance(part, (datetime.date, datetime.time)):
                temporal.append((path, type(part).__name__))
                return part.isoformat()
            if isinstance(part, dict):
                return {key: encode(item, [*path, key]) for key, item in part.items()}
            if isinstance(part, list):
                return [encode(item, [*path, index]) for index, item in enumerate(part)]
            return part

        manifest = encode(value.manifest, [])
        response = {
            "sha256": value.sha256,
            "files": value.files,
            "manifest": manifest,
            "manifest_temporal": temporal,
            "worker_pid": os.getpid(),
            "address_space": resource.getrlimit(resource.RLIMIT_AS)[0],
        }
        code = 0
    except SubmissionRejected as error:
        response = {"reason": error.reason, "detail": error.detail[:2000]}
        code = 2
    except (MemoryError, RecursionError):
        response = {"reason": "import_resource", "detail": "parser resource budget exceeded"}
        code = 2
    print(json.dumps(response))
    return code


if __name__ == "__main__":
    raise SystemExit(main())

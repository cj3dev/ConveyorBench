"""Repository-wide pytest settings.

Tests load baseline and example controllers from the source tree. A bytecode cache written next to them
(`__pycache__/controller.*.pyc`) makes the folder an invalid submission, so a second test run in the same
checkout failed. No test process, and no child it starts, writes bytecode.
"""

import os
import sys

sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

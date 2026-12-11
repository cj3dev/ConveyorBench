"""Identify trusted replay output failures without classifying other engine I/O."""

from conveyorbench.engine import ReplayWriter as EngineReplayWriter


class ReplayWriteError(OSError):
    """Only a trusted replay sink may raise this infrastructure error."""


class ReplayWriter(EngineReplayWriter):
    def _fail(self, exc: OSError) -> None:
        try:
            super()._fail(exc)
        except OSError as error:
            raise ReplayWriteError(str(error)) from error

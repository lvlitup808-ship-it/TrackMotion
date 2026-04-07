# utils/logger.py
# Structured logger with level filtering and ISO timestamps.

import os
import time

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

_LEVELS = {"DEBUG": 0, "INFO": 1, "WARN": 2, "ERROR": 3}


class Logger:
    def __init__(self, name: str):
        self.name = name
        self._min_level = _LEVELS.get(LOG_LEVEL, 1)

    def _log(self, level: str, msg: str):
        if _LEVELS.get(level, 0) >= self._min_level:
            ts = time.strftime("%Y-%m-%dT%H:%M:%S")
            print(f"[{ts}] [{self.name}] {level}: {msg}", flush=True)

    def debug(self, msg: str):
        self._log("DEBUG", msg)

    def info(self, msg: str):
        self._log("INFO", msg)

    def warn(self, msg: str):
        self._log("WARN", msg)

    def error(self, msg: str):
        self._log("ERROR", msg)

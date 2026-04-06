# utils/logger.py — stub logger for local testing

import time

class Logger:
    def __init__(self, name: str):
        self.name = name

    def _log(self, level: str, msg: str):
        ts = time.strftime("%H:%M:%S")
        print(f"[{ts}] [{self.name}] {level}: {msg}")

    def info(self, msg: str):
        self._log("INFO", msg)

    def error(self, msg: str):
        self._log("ERROR", msg)

    def warn(self, msg: str):
        self._log("WARN", msg)

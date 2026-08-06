"""Loads `.env` into `os.environ` once, at import time.

`api/main.py` and `migrations/env.py` both import this module first (before
reading `DATABASE_URL`, `MODEL_API_KEY`, etc.) so both entry points see the
same environment without duplicating a `load_dotenv()` call. Every other
module that reads one of these vars (`core/memory/repo.py`,
`domains/suraksha/register.py`, the pattern/vision agents) does so lazily
inside a function body, so it only needs `os.environ` to already be
populated by the time that function runs -- it does not need to import this
module itself.
"""
from __future__ import annotations

from dotenv import load_dotenv

load_dotenv()

"""
Настройки для проверок: те же savdex.settings, но APP_ENV по умолчанию —
local, как было у проверок всегда.

Без APP_ENV настройки считают окружение боевым (savdex/settings.py, DEBUG;
проверка 16.12, №4) и без ключа не запускаются. Значение ставится в
окружение процесса, а не только сюда: проверки запускают Django и
отдельными процессами с окружением pytest. Явно заданный APP_ENV не
трогаем.
"""

from __future__ import annotations

import os

os.environ.setdefault("APP_ENV", "local")

from savdex.settings import *  # noqa: F403

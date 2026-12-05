"""Run the web app: python -m app"""

from __future__ import annotations

import os

import uvicorn

from app.main import create_app
from app.store import CaseStore
from shared.config import load_settings

DB_FILENAME = "web.sqlite3"


def main() -> None:
    os.environ.pop("OPENAI_API_KEY", None)
    settings = load_settings()
    store = CaseStore(settings.data_dir / DB_FILENAME)
    uvicorn.run(create_app(settings, store), host=settings.bind_host, port=settings.web_port, log_level="info")


if __name__ == "__main__":
    main()

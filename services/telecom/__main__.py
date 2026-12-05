"""Run the telecom API: python -m services.telecom"""

from __future__ import annotations

import uvicorn

from services.telecom.app import create_app
from services.telecom.store import TelecomStore
from shared.config import load_settings

DB_FILENAME = "telecom.sqlite3"


def main() -> None:
    settings = load_settings()
    store = TelecomStore(settings.data_dir / DB_FILENAME)
    app = create_app(store)
    uvicorn.run(app, host=settings.bind_host, port=settings.telecom_api_port, log_level="info", access_log=True)


if __name__ == "__main__":
    main()

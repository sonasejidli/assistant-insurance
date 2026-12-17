"""ASGI entry point: uvicorn App.main:app"""

import logging

from App.bootstrap import create_app


logging.basicConfig(level=logging.INFO)
app = create_app()

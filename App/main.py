"""ASGI entry point: uvicorn App.main:app"""

from App.bootstrap import create_app
from App.shared.infrastructure import telemetry


telemetry.configure_logging()
telemetry.configure("api")
app = telemetry.traced(create_app(telemetry.FRAMEWORK))

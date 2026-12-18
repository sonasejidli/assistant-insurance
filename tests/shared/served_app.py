"""A small application for the test of what a running server writes: uvicorn tests.shared.served_app:app"""

from fastapi import FastAPI

from App.shared.infrastructure import telemetry


telemetry.configure_logging()
plain = FastAPI(telemetry=telemetry.FRAMEWORK)


@plain.get("/items/{item_id}")
def item(item_id: str):
    return {}


@plain.get("/crash")
def crash():
    raise RuntimeError("the text of an error, with what a person sent")


@plain.get("/livez")
def alive():
    return {}


app = telemetry.traced(plain)

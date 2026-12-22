import asyncio

from mangum import Mangum

from maxi.api.app import app

adapter = Mangum(app)


def handler(event: dict, context: object) -> dict:
    # Python 3.14 no longer creates an event loop implicitly for Mangum.
    with asyncio.Runner():
        return adapter(event, context)

"""Start a loopback test API with one read pause per inference. See fixtures/README.md."""
import asyncio
import time

import httpx
import uvicorn

from maas_platform.api import create_app


class PausedRead(httpx.AsyncByteStream):
    def __init__(self, original, start_after, delay):
        self.original = original
        self.pause_at = time.monotonic() + start_after
        self.delay = delay

    async def __aiter__(self):
        async for chunk in self.original:
            if self.pause_at is not None and time.monotonic() >= self.pause_at:
                self.pause_at = None
                print(f'Pausing one GPUStack response read for {self.delay}s', flush=True)
                await asyncio.sleep(self.delay)
            yield chunk

    async def aclose(self):
        await self.original.aclose()


async def pause_response(response, *, nonstream_delay):
    if response.status_code == 200:
        streaming = response.headers.get('content-type', '').startswith('text/event-stream')
        response.stream = PausedRead(response.stream, start_after=50 if streaming else 0,
                                     delay=80 if streaming else nonstream_delay)


if __name__ == '__main__':
    import argparse
    from functools import partial
    import os

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--nonstream-delay', type=int, default=130)
    args = parser.parse_args()
    if not os.environ['MAAS_DATABASE_URL'].split('?')[0].endswith('_test'):
        raise SystemExit('Use an isolated test database ending in _test')
    app = create_app()
    pause = partial(pause_response, nonstream_delay=args.nonstream_delay)
    app.state.sync_ingress.client_factory = lambda **kwargs: httpx.AsyncClient(
        event_hooks={'response': [pause]}, **kwargs)
    uvicorn.run(app, host='127.0.0.1', port=args.port, access_log=False)

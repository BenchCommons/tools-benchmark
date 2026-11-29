#!/usr/bin/env python3
"""Forward TCP connections from one port to one target. Python 3 standard library only.

    python3 http_forward.py <listen-port> <target-host> <target-port>

Runs inside the forwarder container of `tools/run_http.py` (spec 013): the service
container sits on an internal Docker network with no route out, and this process
is the only thing that can reach it. It listens on all addresses of its own
container, connects only to the one target it was given, and copies bytes both
ways. It parses nothing and keeps no state.
"""
import asyncio
import sys

CONNECT_TIMEOUT = 5.0


async def _pipe(reader, writer):
    try:
        while True:
            chunk = await reader.read(65536)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (ConnectionError, asyncio.CancelledError, OSError):
        pass
    finally:
        try:
            writer.close()
        except OSError:
            pass


def _handler(host, port):
    async def handle(client_reader, client_writer):
        try:
            upstream_reader, upstream_writer = await asyncio.wait_for(
                asyncio.open_connection(host, port), CONNECT_TIMEOUT)
        except (OSError, asyncio.TimeoutError):
            client_writer.close()  # the service is not up yet: the verifier retries
            return
        await asyncio.gather(_pipe(client_reader, upstream_writer),
                             _pipe(upstream_reader, client_writer))
    return handle


async def serve(listen_port, host, port):
    server = await asyncio.start_server(_handler(host, port), '0.0.0.0', listen_port)
    async with server:
        await server.serve_forever()


def main(argv):
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[0], file=sys.stderr)
        return 2
    try:
        listen_port, target_port = int(argv[0]), int(argv[2])
    except ValueError:
        print('ports must be integers', file=sys.stderr)
        return 2
    if not (1 <= listen_port <= 65535 and 1 <= target_port <= 65535):
        print('ports must be 1-65535', file=sys.stderr)
        return 2
    asyncio.run(serve(listen_port, argv[1], target_port))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

"""Real-socket helpers for native MCP transport tests."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
import socket
import sys

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from sse_starlette.sse import AppStatus, _get_shutdown_state
from starlette.applications import Starlette
import uvicorn


@dataclass(frozen=True)
class RunningUvicorn:
    base_url: str
    server: uvicorn.Server
    task: asyncio.Task[None]


SSE_WATCHER_DRAIN_TIMEOUT = 2.0


def _prepare_sse_watcher_for_server() -> None:
    state = _get_shutdown_state()
    if state.watcher_started or state.events:
        raise RuntimeError("previous native MCP SSE watcher was not drained")
    AppStatus.should_exit = False


async def _drain_sse_watcher() -> None:
    state = _get_shutdown_state()
    AppStatus.should_exit = True

    async def wait_until_drained() -> None:
        while state.watcher_started or state.events:
            await asyncio.sleep(0.01)

    try:
        await asyncio.wait_for(
            wait_until_drained(), timeout=SSE_WATCHER_DRAIN_TIMEOUT
        )
    except TimeoutError as exc:
        raise TimeoutError("native MCP SSE watcher did not drain") from exc
    AppStatus.should_exit = False


async def _stop_uvicorn(
    server: uvicorn.Server,
    task: asyncio.Task[None],
) -> None:
    server.should_exit = True
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=5)
    except TimeoutError:
        server.force_exit = True
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=2)
        except TimeoutError:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _drain_cleanup(cleanup: asyncio.Task[None]) -> BaseException | None:
    """Finish cleanup despite caller cancellation and retrieve its outcome."""
    cancelled_during_cleanup = False
    while not cleanup.done():
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            if not cleanup.cancelled():
                cancelled_during_cleanup = True
        except BaseException:
            break

    cleanup_error: BaseException | None = None
    try:
        cleanup.result()
    except BaseException as exc:
        cleanup_error = exc
    if cancelled_during_cleanup:
        return asyncio.CancelledError()
    return cleanup_error


@asynccontextmanager
async def run_uvicorn(app: Starlette) -> AsyncIterator[RunningUvicorn]:
    """Run Uvicorn on a pre-opened port-zero socket and drain it on exit."""
    _prepare_sse_watcher_for_server()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    task: asyncio.Task[None] | None = None
    server: uvicorn.Server | None = None
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                app,
                host="127.0.0.1",
                port=port,
                workers=1,
                access_log=False,
                log_level="critical",
                proxy_headers=False,
                forwarded_allow_ips="127.0.0.1",
                timeout_graceful_shutdown=2,
            )
        )
        task = asyncio.create_task(server.serve(sockets=[listener]))
        for _ in range(500):
            if server.started:
                break
            if task.done():
                await task
                raise RuntimeError("Uvicorn exited before startup")
            await asyncio.sleep(0.01)
        else:
            raise TimeoutError("Uvicorn did not start")
        yield RunningUvicorn(
            base_url=f"http://127.0.0.1:{port}",
            server=server,
            task=task,
        )
    finally:
        active_error = sys.exc_info()[1]
        cleanup_error: BaseException | None = None
        try:
            if server is not None and task is not None:
                cleanup_error = await _drain_cleanup(
                    asyncio.create_task(_stop_uvicorn(server, task))
                )
            watcher_error = await _drain_cleanup(
                asyncio.create_task(_drain_sse_watcher())
            )
            if cleanup_error is None:
                cleanup_error = watcher_error
        finally:
            listener.close()
        if isinstance(cleanup_error, asyncio.CancelledError):
            raise cleanup_error
        if cleanup_error is not None and active_error is None:
            raise cleanup_error


@asynccontextmanager
async def mcp_client(
    url: str,
    token: str,
    *,
    headers: Mapping[str, str] | None = None,
) -> AsyncIterator[Client]:
    request_headers = {"Authorization": f"Bearer {token}"}
    request_headers.update(headers or {})
    http_client = httpx2.AsyncClient(
        headers=request_headers,
        timeout=httpx2.Timeout(5.0),
    )
    transport = streamable_http_client(url, http_client=http_client)
    async with http_client, Client(
        transport,
        mode="legacy",
        read_timeout_seconds=5,
    ) as client:
        yield client

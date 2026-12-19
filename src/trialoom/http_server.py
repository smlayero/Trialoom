"""Threaded HTTP adapter for the local and team evaluation service."""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import closing
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
from threading import Thread
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from pydantic import ValidationError

from trialoom.accounts import SESSION_LIFETIME, fingerprint
from trialoom.contracts.http import MAX_REQUEST_BYTES, ApiError

if TYPE_CHECKING:
    from trialoom.remote import Service


class Server(ThreadingHTTPServer):
    # server_close joins in-flight handlers before we release the workspace.
    daemon_threads = False

    def __init__(self, address: tuple[str, int], service: Service):
        self.loop = asyncio.get_running_loop()
        self.service = service
        super().__init__(address, Handler)

    def server_bind(self) -> None:
        # HTTPServer resolves the bound IP back to a hostname on the event loop.
        # Trialoom only needs the bound address and the OS-assigned port.
        TCPServer.server_bind(self)
        self.server_name = str(self.server_address[0])
        self.server_port = self.server_address[1]


class Handler(BaseHTTPRequestHandler):
    server: Server
    timeout = 10

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def origin_scheme(self) -> str:
        origin = urlsplit(self.headers.get("Origin", ""))
        if (
            origin.scheme not in {"http", "https"}
            or not origin.hostname
            or origin.netloc.lower() != self.headers.get("Host", "").lower()
            or origin.username is not None
            or origin.path
            or origin.query
            or origin.fragment
            or self.headers.get("Sec-Fetch-Site") not in {None, "same-origin"}
        ):
            raise ApiError(403, "Browser requests must come from this console")
        return origin.scheme

    def local_console(self, scheme: str) -> bool:
        port = self.server.server_port
        hosts = {f"localhost:{port}", f"127.0.0.1:{port}"}
        if port == 80:
            hosts.update({"localhost", "127.0.0.1"})
        return (
            self.server.service.accounts.local
            and self.client_address[0] == "127.0.0.1"
            and self.headers.get("Host", "").lower() in hosts
            and scheme == "http"
        )

    def session_token(self, name: str) -> str:
        try:
            cookie = SimpleCookie(self.headers.get("Cookie", ""))
        except CookieError:
            return ""
        token = cookie[name].value if name in cookie else ""
        return token if re.fullmatch(r"[a-zA-Z0-9_-]{43}", token) else ""

    def handle_api(self) -> None:
        if self.command == "GET":
            from trialoom.console import asset

            static = asset(self.path)
            if static is not None:
                data, content_type = static
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header(
                    "Content-Security-Policy",
                    "default-src 'self'; script-src 'self'; "
                    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                    "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'",
                )
                self.end_headers()
                self.wfile.write(data)
                return
        status = 500
        response: dict[str, Any] = {"error": "Internal server error"}
        set_cookie = None
        try:
            auth = self.headers.get("Authorization", "")
            session_route = self.path in {
                "/v1/session",
                "/v1/session/login",
                "/v1/session/local",
                "/v1/session/logout",
            }
            authority = self.headers.get("Host", "").lower()
            cookie_name = "trialoom_session_" + fingerprint(authority)[:16]
            cookie = self.session_token(cookie_name)
            browser_owner = None if auth else self.headers.get("X-Trialoom-Account", "")
            if not session_route and not (auth or cookie or browser_owner):
                raise ApiError(401, "Sign in or provide a bearer token")
            if auth and (not auth.startswith("Bearer ") or not auth[7:]):
                raise ApiError(401, "Invalid authorization header")
            scheme = "http"
            body: object = None
            if self.command == "POST":
                if session_route or browser_owner is not None:
                    scheme = self.origin_scheme()
                if self.headers.get_content_type() != "application/json":
                    raise ApiError(415, "Expected application/json")
                length = self.headers.get("Content-Length", "")
                if not length.isascii() or not length.isdigit() or len(length) > 8:
                    raise ApiError(400, "Invalid content length")
                if int(length) > MAX_REQUEST_BYTES:
                    raise ApiError(413, "Request body exceeds 64 KiB")
                body = json.loads(self.rfile.read(int(length)))
            if session_route:
                operation = self.server.service.browser_session(
                    self.command,
                    self.path,
                    cookie,
                    body,
                    self.local_console(scheme),
                    self.headers.get("X-Trialoom-Account", ""),
                )
                login = asyncio.run_coroutine_threadsafe(operation, self.server.loop)
                response, token = login.result()
                status = 200
                if token is not None:
                    max_age = SESSION_LIFETIME if token else 0
                    set_cookie = (
                        f"{cookie_name}={token}; Path=/v1/; HttpOnly; "
                        f"SameSite=Strict; Max-Age={max_age}"
                    )
                    if scheme == "https":
                        set_cookie += "; Secure"
            else:
                request = self.server.service.dispatch(
                    self.command,
                    self.path,
                    auth[7:] if auth else cookie,
                    body,
                    browser_owner=browser_owner,
                )
                future = asyncio.run_coroutine_threadsafe(request, self.server.loop)
                status, response = future.result()
        except ApiError as exc:
            status, response = exc.status, {"error": str(exc), **exc.details}
        except (ValidationError, ValueError, RecursionError):
            status, response = 400, {"error": "Invalid request body"}
        except Exception:
            # The HTTP response never includes paths, request data or host exceptions.
            status, response = 500, {"error": "Internal server error"}
        data = json.dumps(response, ensure_ascii=True).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        if set_cookie is not None:
            self.send_header("Set-Cookie", set_cookie)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = handle_api
    do_POST = handle_api


async def serve(service: Service, port: int, *, host: str = "127.0.0.1") -> None:
    with closing(service):
        await _serve_until_shutdown(service, port, host)


async def _serve_until_shutdown(service: Service, port: int, host: str) -> None:
    if service.accounts.local and host != "127.0.0.1":
        raise ValueError("Local mode must listen on 127.0.0.1")
    server = Server((host, port), service)
    thread = Thread(target=server.serve_forever, daemon=True)
    try:
        thread.start()
        try:
            print(json.dumps({"url": f"http://{host}:{server.server_port}"}), flush=True)
            await service.suites.watch_idle()
        finally:
            service.stopping = True
            await asyncio.to_thread(server.shutdown)
            await service.shutdown()
    finally:
        # The loop must stay available to handlers waiting on dispatch().
        await asyncio.to_thread(server.server_close)

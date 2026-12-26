"""Refuses requests to the window's local server that do not come from the window."""

import bottle

_EMBEDDED = ("iframe", "frame", "embed", "object")


def refuse_foreign_requests():
    env = bottle.request.environ
    host = env.get("HTTP_HOST", "").lower()
    port = env.get("SERVER_PORT")
    origin = env.get("HTTP_ORIGIN")
    is_socket = env.get("wsgi.websocket") is not None or env.get("PATH_INFO") == "/eel"

    allowed = (
        host in (f"localhost:{port}", f"127.0.0.1:{port}")
        # The browser sets Origin and a page cannot fake it. Sockets always send one.
        and (origin == f"http://{host}" or (origin is None and not is_socket))
        and env.get("HTTP_SEC_FETCH_DEST") not in _EMBEDDED
    )
    if not allowed:
        raise bottle.HTTPResponse("Refused", status=403)


def install(app=None):
    (app or bottle.default_app()).add_hook("before_request", refuse_foreign_requests)

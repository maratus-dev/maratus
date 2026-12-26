"""A reference HTTP handler over one model: what a web page or a JavaScript client needs, in one function.

`handle(engine, method, path, body)` turns an HTTP request into a status and JSON data; put it behind the web framework
you already have (FastAPI, Flask, aiohttp, Django), with its authentication and its limits. This file is an example,
not a server to deploy: the stdlib server below is only to try it on your own machine, and it listens on 127.0.0.1.

    python examples/http_handler.py examples/shop/model.yaml shop.duckdb [PORT]
    curl localhost:8000/schema                                             # the JSON Schema of a request
    curl localhost:8000/explain?reference=arpu@D7
    curl -d '{"measures": ["revenue", "arpu@D7"], "by": ["cohort_month"]}' localhost:8000/query

Routes:
    GET  /catalog                  what can be asked: measures, dimensions, modifiers
    GET  /schema                   the JSON Schema of a request (generate a form or TypeScript types from it)
    GET  /explain?reference=REF    what a measure reference counts
    GET  /values?dimension=D[&search=TEXT][&limit=N]   a dimension's values as in the data, for a filter's choices
    POST /query                    a request as JSON -> {columns: [{name, role, type}], rows, notes, sql}; at most MAX_ROWS rows

A request the model cannot answer is a 400 with {"error": "..."} that says why, in the engine's words.
"""
from __future__ import annotations

import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from maratus import Engine, QueryError
from maratus.limits import capped

MAX_BODY = 1 << 20          # a request is a few hundred bytes; a megabyte is already far too much
MAX_ROWS = 10_000           # rows of an answer: a request by a key of millions of values is cut in the database, not here

ROUTES = {"/catalog": "GET", "/schema": "GET", "/explain": "GET", "/values": "GET", "/query": "POST"}


def handle(engine: Engine, method: str, path: str, body: bytes = b"") -> tuple[int, dict[str, Any]]:
    """An HTTP request -> (status, JSON data). `path` may carry a query string (/explain?reference=arpu)."""
    url = urlsplit(path)
    if url.path not in ROUTES:
        return 404, {"error": f"no route {url.path}; routes: {', '.join(ROUTES)}"}
    if method != ROUTES[url.path]:
        return 405, {"error": f"{url.path} takes {ROUTES[url.path]}"}
    request = None
    try:
        if url.path == "/catalog":
            return 200, engine.catalog()
        if url.path == "/schema":
            return 200, engine.request_schema()
        if url.path == "/explain":
            reference = parse_qs(url.query).get("reference")
            if not reference:
                return 400, {"error": "explain: expected ?reference=MEASURE, e.g. ?reference=arpu@D7"}
            return 200, {"reference": reference[0], "explain": engine.explain(reference[0])}
        if url.path == "/values":
            args = parse_qs(url.query)
            limit = args.get("limit", ["50"])[0]
            if not args.get("dimension") or not limit.isdigit():
                return 400, {"error": "values: expected ?dimension=NAME, and if needed &search=TEXT and &limit=N (a whole number)"}
            rows = engine.values(args["dimension"][0], args.get("search", [None])[0], int(limit))
            return 200, {"dimension": args["dimension"][0], "values": [{"value": v, "rows": n} for v, n in rows]}
        try:
            request = json.loads(body)
        except ValueError as e:                     # bad JSON or bad UTF-8
            return 400, {"error": f"the body is not a JSON request: {e}"}
        except RecursionError:                      # [[[[... nested a few thousand deep: json.loads runs out of stack
            return 400, {"error": "the body is not a JSON request: nested too deep"}
        result = engine.run(capped(request, MAX_ROWS))
        out = result.to_dict()
        if len(out["rows"]) > MAX_ROWS:
            out["notes"].append({"code": "ROWS_CUT", "text": f"only the first {MAX_ROWS:,} rows: narrow the request, or use sort and limit"})
            out["rows"] = out["rows"][:MAX_ROWS]
        return 200, out | {"sql": result.sql}
    except QueryError as e:                         # a stable code to branch on, the name probably meant, the nearest requests answered
        near = e.alternatives_to(request) if request is not None else ()    # of the request as sent, not of its capped copy
        return 400, {"error": str(e), "code": e.code, "suggestion": e.suggestion, "alternatives": [a.as_dict() for a in near]}


def serve(engine: Engine, port: int = 8000) -> ThreadingHTTPServer:
    """A stdlib server over `handle` on 127.0.0.1 (never all interfaces), for trying the handler; call serve_forever()."""

    class Handler(BaseHTTPRequestHandler):
        def _answer(self, body: bytes = b"") -> None:
            status, data = handle(engine, self.command, self.path, body)
            out = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def do_GET(self) -> None:
            self._answer()

        def do_POST(self) -> None:
            size = int(self.headers.get("Content-Length") or 0)
            if size > MAX_BODY:
                self.send_error(413, f"a request is at most {MAX_BODY} bytes")
                return
            self._answer(self.rfile.read(size))

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit("usage: python examples/http_handler.py MODEL DUCKDB_FILE [PORT]")
    server = serve(Engine.from_file(sys.argv[1], con=sys.argv[2]), int(sys.argv[3]) if len(sys.argv) > 3 else 8000)
    print(f"http://127.0.0.1:{server.server_address[1]}/schema  (Ctrl+C stops)")
    server.serve_forever()

"""The reference HTTP handler of examples/http_handler.py, called through its stdlib server as a web page would."""
from __future__ import annotations

import http.client
import importlib.util
import json
import threading
import urllib.error
import urllib.request

import pytest
from conftest import MODEL

from maratus import Engine

spec = importlib.util.spec_from_file_location("http_handler", MODEL.parents[1] / "http_handler.py")
http_handler = importlib.util.module_from_spec(spec)
spec.loader.exec_module(http_handler)


@pytest.fixture(scope="module")
def url(con):
    server = http_handler.serve(Engine.from_file(MODEL, con=con), port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    host, port = server.server_address[:2]
    yield f"http://{host}:{port}"
    server.shutdown()
    server.server_close()


def call(url: str, path: str, body: bytes | None = None) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(urllib.request.Request(url + path, data=body), timeout=30) as r:
            assert r.headers["Content-Type"] == "application/json; charset=utf-8"
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}") if e.headers.get_content_type() == "application/json" else {}


def test_it_listens_on_the_loopback_only(url):
    assert url.startswith("http://127.0.0.1:")


def test_a_query_answers_with_the_rows_of_the_hand_written_sql(url, con):
    body = json.dumps({"measures": ["revenue", "spend"], "by": ["country"]}).encode()
    status, data = call(url, "/query", body)
    want = con.execute("""SELECT c.country, sum(o.amount) FROM orders o LEFT JOIN customers c USING (customer_id)
                          GROUP BY ALL""").fetchall()
    assert status == 200 and [(c["name"], c["role"], c["type"]) for c in data["columns"]] == \
        [("country", "key", "string"), ("revenue", "measure", "number"), ("spend", "measure", "null")]
    got = {r[0]: r[1] for r in data["rows"]}
    assert got.keys() == {w[0] for w in want} and all(got[k] == pytest.approx(float(v)) for k, v in want)
    assert all(r[2] is None for r in data["rows"]) and any(n["code"] == "NO_LINK" and "no link to country" in n["text"] for n in data["notes"])
    assert data["sql"].startswith("WITH")


def test_catalog_schema_and_explain(url):
    status, catalog = call(url, "/catalog")
    assert status == 200 and "arpu" in [m["name"] for m in catalog["measures"]]
    status, schema = call(url, "/schema")
    assert status == 200 and schema["type"] == "object" and "measures" in schema["properties"]
    status, explain = call(url, "/explain?reference=arppu@paid")
    assert status == 200 and explain["explain"].startswith("arppu@paid = CASE WHEN")
    status, values = call(url, "/values?dimension=country&search=f")
    assert status == 200 and values == {"dimension": "country", "values": [{"value": "FR", "rows": 127}]}


@pytest.mark.parametrize("path, body, status, error", [
    ("/query", b'{"measures": ["revenue@whales"]}', 400, "unknown modifier 'whales'"),
    ("/query", b"{measures", 400, "the body is not a JSON request"),
    ("/query", b'["revenue"]', 400, "query: expected a mapping"),
    ("/query", b"\xff", 400, "the body is not a JSON request"),
    ("/explain", None, 400, "expected ?reference="),
    ("/explain?reference=nothing", None, 400, "nothing"),
    ("/values", None, 400, "expected ?dimension=NAME"),
    ("/values?dimension=country&limit=x", None, 400, "expected ?dimension=NAME"),
    ("/values?dimension=month", None, 400, "a calendar dimension"),
    ("/query", None, 405, "/query takes POST"),
    ("/schema", b"{}", 405, "/schema takes GET"),
    ("/sql", None, 404, "no route /sql"),
])
def test_a_request_it_cannot_answer_says_why(url, path, body, status, error):
    code, data = call(url, path, body)
    assert code == status and error in data["error"]


def test_a_refused_request_carries_the_error_s_code_and_the_name_meant(url):
    code, data = call(url, "/query", json.dumps({"measures": ["sales"]}).encode())
    assert code == 400 and data["code"] == "UNKNOWN_MEASURE" and data["suggestion"] == "revenue", data
    assert data["alternatives"] == [{"request": {"measures": ["revenue"]}, "change": "revenue instead of sales: 'sales' is a synonym of it", "kind": "name"}]


def test_a_body_too_large_is_refused_before_it_is_read(url):
    host, port = url[7:].split(":")
    c = http.client.HTTPConnection(host, int(port), timeout=30)
    c.putrequest("POST", "/query")
    c.putheader("Content-Length", str(http_handler.MAX_BODY + 1))
    c.endheaders()                                    # the headers only: the server answers without reading the body
    assert c.getresponse().status == 413
    c.close()

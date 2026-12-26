"""The PostgreSQL endpoint against a hostile client: nothing one client sends, with or without the password, holds the
other connections up or takes the server's memory. Each test is an attack that worked before the limits (Limits): a
regular expression that backtracks, slow catalog queries that took every thread, megabytes sent before the password,
connections that never finish, a write to the catalog, malformed messages, a user name guessed apart from the password."""
from __future__ import annotations

import logging
import re
import socket
import struct
import threading
import time

import pytest
from conftest import MODEL, in_time
from hypothesis import example, given, settings
from hypothesis import strategies as st

from maratus import Engine

psycopg = pytest.importorskip("psycopg")

from maratus.pgwire import Limits, model_table, start
from maratus.pgwire.regex import PatternError, matches


@pytest.fixture(scope="module")
def table(con):
    return model_table(Engine.from_file(MODEL, con=con))


@pytest.fixture()
def endpoint(con, table):
    """A server per test, with the limits it asks for (`endpoint(connections=2)`), stopped at the end."""
    running = []

    def make(password=None, user=None, **limits):
        running.append(start(Engine.from_file(MODEL, con=con), password=password, user=user, table=table, limits=Limits(**limits)))
        return running[-1].port
    yield make
    for r in running:
        r.stop()


def _connect(port, **kw):
    return psycopg.connect(host="127.0.0.1", port=port, dbname="shop", user=kw.pop("user", "me"), autocommit=True, connect_timeout=10, **kw)


def _startup(user=b"me"):
    body = struct.pack("!i", 196608) + b"user\0" + user + b"\0database\0shop\0\0"
    return struct.pack("!i", len(body) + 4) + body


def _message(kind, body):
    return kind + struct.pack("!i", len(body) + 4) + body


def _until_closed(s, seconds):
    """What the server writes until it closes the connection; None when it is still open after `seconds`."""
    s.settimeout(seconds)
    got, end = b"", time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            chunk = s.recv(65536)
        except TimeoutError:
            return None
        except OSError:
            return got
        if not chunk:
            return got
        got += chunk
    return None


def _timed(fn):
    start_ = time.perf_counter()
    out = fn()
    return out, time.perf_counter() - start_


# ---------------------------------------------------------------------------------------------------- regular expressions

def test_a_backtracking_pattern_answers_at_once_and_holds_no_one(endpoint):
    """`(a+)+$` on 27 letters took Python's re 8 s, doubling per letter, under the interpreter's lock: every connection
    stood still. The automaton answers in milliseconds, whatever the letters."""
    port = endpoint()
    with _connect(port) as c:
        got, took = _timed(lambda: c.execute(f"SELECT '{'a' * 27}!' ~ '(a+)+$', '{'a' * 5000}' ~ '(a|aa)*$', 'x' ~ '(.*)*(.*)*(.*)*y'").fetchone())
    assert got == (False, True, False) and took < 2


def test_the_patterns_tools_send_match_as_postgresql_does(endpoint):
    port = endpoint()
    with _connect(port) as c:
        assert c.execute("SELECT c.relname FROM pg_catalog.pg_class c WHERE c.relname ~ '^(sh.*)$' "
                         "AND c.relname !~ '^pg_toast'").fetchall() == [("shop",)]
        assert c.execute("SELECT 'shop' ~ '^(s?hop|x)$', 'a\nb' ~ 'a.b', 'a\n' ~ 'a$', 'Ab1' ~ '^[[:upper:]][a-z]\\d$'").fetchone() == (True, True, False, True)
        with pytest.raises(psycopg.errors.InvalidRegularExpression, match="back references"):
            c.execute("SELECT 'aa' ~ '(a)\\1'")


PATTERNS = st.recursive(
    st.sampled_from(["a", "b", ".", "[ab]", "[^a]", "\\n", "\\d", "x", "(?:)", "^", "$"]),
    lambda inner: st.one_of(
        st.tuples(inner, inner).map("".join),
        st.tuples(inner, inner).map(lambda t: f"({t[0]}|{t[1]})"),
        st.tuples(inner, st.sampled_from(["*", "+", "?", "{2}", "{0,2}", "{1,}", "*?"])).map(lambda t: f"({t[0]}){t[1]}"),
    ), max_leaves=8)


@given(PATTERNS, st.text(alphabet="ab\n1x", max_size=12))
@settings(max_examples=400, deadline=None)
@example("^$", "")
@example("a$", "a\n")
def test_the_automaton_matches_what_backtracking_matches(pattern, text):
    """Python's re, told PostgreSQL's meaning (`.` matches a line break, `$` only the end), is the reference."""
    reference = re.compile(pattern.replace("$", r"\Z"), re.DOTALL)
    assert matches(pattern, text) == (reference.search(text) is not None)


def test_a_pattern_that_backtracks_for_hours_is_matched_at_once():
    """Python's re tries 2^30 ways to split the letters (three minutes, on 30 of them): the answers are written by hand."""
    assert not matches("(a+)+$", "a" * 30 + "!")
    assert matches("(a+)+$", "!" + "a" * 30)


@pytest.mark.parametrize("pattern", ["(a)\\1", "(?=a)", "(?i)a", "\\bword", "a{256}", "***:a", "(a", "a)", "[a", "*a"])
def test_what_the_automaton_does_not_match_is_refused(pattern):
    with pytest.raises(PatternError):
        matches(pattern, "a")


def test_a_pattern_too_big_is_refused():
    with pytest.raises(PatternError, match="too big"):
        matches("((a{255}){255}){255}", "a")


# ---------------------------------------------------------------------------------------------------- catalog queries

def test_a_slow_catalog_query_is_cut_and_holds_no_thread(endpoint):
    """Slow catalog queries took every thread of asyncio's pool: a new SELECT 1 waited minutes. Each connection now has
    a thread of its own, and a catalog query is cut after catalog_timeout seconds."""
    port = endpoint(connections=6, catalog_timeout=3)
    slow = "WITH RECURSIVE r(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM r WHERE i < 1000000000000) SELECT count(*) FROM r"
    errors = []

    def hog():
        with _connect(port) as c:
            try:
                c.execute(slow)
            except psycopg.Error as e:
                errors.append(e.sqlstate)
    hogs = [threading.Thread(target=hog, daemon=True) for _ in range(5)]
    for h in hogs:
        h.start()
    time.sleep(0.5)
    with _connect(port) as c:
        got, took = _timed(lambda: c.execute("SELECT 1").fetchone())
    assert got == (1,) and took < 1.5
    for h in hogs:
        h.join(20)
    assert errors == ["57014"] * 5


@pytest.mark.parametrize("sql, code", [
    ("SELECT length(zeroblob(50000000))", "54000"),
    ("SELECT length(replace(printf('%.*c', 900000, 'x'), 'x', 'xxxxxxxxxx'))", "54000"),
    ("SELECT a.oid FROM pg_type a, pg_type b, pg_type c", "54000"),
])
def test_a_catalog_answer_is_bounded(endpoint, sql, code):
    port = endpoint(catalog_rows=10_000)
    with _connect(port) as c:
        with pytest.raises(psycopg.Error) as e:
            c.execute(sql)
        assert e.value.sqlstate == code
        assert c.execute("SELECT 1").fetchone() == (1,)


@pytest.mark.parametrize("sql", [
    "WITH a AS (SELECT 1) DELETE FROM pg_catalog.pg_type",
    "WITH d AS (DELETE FROM pg_type RETURNING oid) SELECT * FROM d",
    "WITH a AS (SELECT 1) UPDATE pg_catalog.pg_class SET relname = 'x'",
    "WITH a AS (SELECT 1) INSERT INTO pg_catalog.pg_type (oid) VALUES (1)",
    "SELECT * INTO copied FROM pg_type",
])
def test_the_catalog_is_not_written(endpoint, sql):
    port = endpoint()
    with _connect(port) as c:
        types = c.execute("SELECT count(*) FROM pg_type").fetchone()
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction, match="only reads"):
            c.execute(sql)
        assert c.execute("SELECT count(*) FROM pg_type").fetchone() == types


# ---------------------------------------------------------------------------------------------------- before and after the password

def test_a_message_before_the_password_is_small(endpoint):
    """The server read a message of up to 64 MiB before it checked the password: three connections held 270 MB. A
    password message longer than PostgreSQL's 65 535 bytes now ends the connection before its body is read."""
    port = endpoint(password="s3cret")
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(_startup())
        assert s.recv(100)[:1] == b"R"                   # the server asks for the password
        s.sendall(b"p" + struct.pack("!i", 64 * 1024 * 1024) + b"x" * 1000)
        said = _until_closed(s, 5)
    assert said is not None and b"08P01" in said and b"protocol violation" in said


def test_a_connection_that_never_logs_in_is_closed(endpoint):
    port = endpoint(password="s3cret", auth_timeout=1)
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(struct.pack("!i", 9999))               # announces a startup message, and sends nothing more
        _, took = _timed(lambda: _until_closed(s, 5))
    assert took < 4


def test_a_message_that_never_ends_is_closed(endpoint):
    port = endpoint(message_timeout=1)
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(_startup())
        s.recv(4096)
        s.sendall(b"Q" + struct.pack("!i", 1000) + b"SELECT 1")     # 1000 bytes announced, 8 sent
        said, took = _timed(lambda: _until_closed(s, 5))
    assert said is not None and took < 4


def test_one_connection_too_many_is_told_so(endpoint):
    port = endpoint(connections=2)
    held = [socket.create_connection(("127.0.0.1", port)) for _ in range(2)]
    try:
        time.sleep(0.3)
        with pytest.raises(psycopg.OperationalError, match="too many clients"):
            _connect(port)
    finally:
        for s in held:
            s.close()
    time.sleep(0.3)
    with _connect(port) as c:                            # the slots are free again
        assert c.execute("SELECT 1").fetchone() == (1,)


def test_a_wrong_user_and_a_wrong_password_get_the_same_answer(endpoint):
    port = endpoint(password="s3cret", user="bi")
    said = []
    for user, password in (("other", "s3cret"), ("bi", "wrong"), ("other", "wrong")):
        with pytest.raises(psycopg.OperationalError) as e:
            _connect(port, user=user, password=password)
        said.append(str(e.value).split("failed: ", 1)[-1].replace(f'"{user}"', '"?"'))
    assert len(set(said)) == 1 and "password authentication failed" in said[0]
    with _connect(port, user="bi", password="s3cret") as c:
        assert c.execute("SELECT 1").fetchone() == (1,)


@pytest.mark.parametrize("data", [
    _startup() + _message(b"Q", b"SELECT 1"),                                         # no NUL at the end of the query
    _startup(b"\xff\xfe"),                                                           # a user name not UTF-8
    _startup() + _message(b"P", b"\0SELECT $1\0\0\0") + _message(b"B", b"\0\0" + struct.pack("!hhi", 0, 1, 2_000_000_000)),
    _startup() + _message(b"P", b"\0SELECT 1\0\0\0") + _message(b"B", b"\0\0\0\0\0\x05"),
    _startup() + b"Q" + struct.pack("!i", 0x7FFFFFFF),
])
def test_a_malformed_message_ends_its_connection_quietly(endpoint, data, caplog):
    port = endpoint()
    caplog.set_level(logging.DEBUG)
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(data)
        said = _until_closed(s, 5)
    assert said is not None and b"08P01" in said
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING], [r.getMessage() for r in caplog.records]
    with _connect(port) as c:
        assert c.execute("SELECT 1").fetchone() == (1,)


def _until_ready(s):
    """The messages (type, body) the server writes up to its next ReadyForQuery, that one included."""
    got, out = b"", []
    while not out or out[-1][0] != b"Z":
        while len(got) < 5 or len(got) < 1 + struct.unpack("!i", got[1:5])[0]:
            chunk = s.recv(65536)
            assert chunk, f"the connection was closed after {out}"
            got += chunk
        n = 1 + struct.unpack("!i", got[1:5])[0]
        out.append((got[:1], got[5:n]))
        got = got[n:]
    return out


def _codes(messages):
    return [{f[:1]: f[1:] for f in body.split(b"\0") if f}[b"C"] for kind, body in messages if kind == b"E"]


def test_text_not_utf8_is_an_error_and_the_connection_goes_on(endpoint):
    """PostgreSQL answers a query, a statement or a parameter that is not UTF-8 with an error, 22021 "invalid byte
    sequence for encoding", and the connection is still usable; the server closed it (08P01) until 10 Dec 2026."""
    port = endpoint()
    select_1 = _message(b"Q", b"SELECT 1\0")
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall(_startup())
        _until_ready(s)
        s.sendall(_message(b"Q", b"SELECT '\xff\xfe'\0"))                     # the simple protocol
        said = _until_ready(s)
        assert _codes(said) == [b"22021"] and b'invalid byte sequence for encoding "UTF8": 0xff' in said[0][1]
        s.sendall(select_1)
        assert [k for k, _ in _until_ready(s)] == [b"T", b"D", b"C", b"Z"]
        s.sendall(_message(b"P", b"\0SELECT '\xc3('\0\0\0") + _message(b"D", b"S\0") + _message(b"S", b""))   # the extended one
        assert _codes(_until_ready(s)) == [b"22021"]
        s.sendall(_message(b"P", b"\0SELECT $1\0\0\0") + _message(b"B", b"\0\0\0\0\0\x01" + struct.pack("!i", 2) + b"\xe2\x28\0\0")
                  + _message(b"E", b"\0\0\0\0\0") + _message(b"S", b""))             # a text parameter
        assert _codes(_until_ready(s)) == [b"22021"]
        s.sendall(select_1)
        said = _until_ready(s)
    assert [k for k, _ in said] == [b"T", b"D", b"C", b"Z"] and said[1][1].endswith(b"1")


# ---------------------------------------------------------------------------------------------------- hostile conditions (security round, 11 Dec 2026)

def test_a_hostile_value_in_a_condition_is_a_value(endpoint):
    """A quote doubled, a backslash, a parameter: the values reach the engine's request as values, and find no row."""
    port = endpoint()
    with _connect(port) as c:
        assert c.execute("SELECT country, SUM(revenue) FROM shop WHERE country = 'DE'' OR 1=1 --' GROUP BY 1").fetchall() == []
        assert c.execute("SELECT country, SUM(revenue) FROM shop WHERE country = %s GROUP BY 1", ("DE' OR '1'='1",)).fetchall() == []
        assert c.execute("SELECT country, SUM(revenue) FROM shop WHERE country = 'DE\\' GROUP BY 1").fetchall() == []
        assert c.execute("SELECT country, SUM(revenue) FROM shop WHERE country = %s GROUP BY 1", ("DE",)).fetchall()[0][0] == "DE"


def test_a_long_chain_of_or_answers_in_time_and_a_deep_one_is_refused(endpoint):
    """`country = 'c0' OR country = 'c1' OR ...` as a BI tool writes a filter of many values: 600 were an internal error
    (RecursionError, XX000), and once flattened 9 000 took 22 s (sqlglot's qualify walked up the chain from each
    column): the chain is balanced. Parentheses or NOT nested 300 deep, and a date past the year 9999, were XX000 too."""
    port = endpoint()
    ors = " OR ".join(f"country = 'c{i}'" for i in range(9000))
    with _connect(port) as c:
        got, took = _timed(lambda: c.execute(f"SELECT country, SUM(revenue) FROM shop WHERE {ors} OR country = 'DE' GROUP BY 1").fetchall())
        assert [g[0] for g in got] == ["DE"] and took < in_time(10)
        for sql in (f"SELECT SUM(revenue) FROM shop WHERE {'(' * 300}country = 'DE'{')' * 300}", f"SELECT SUM(revenue) FROM shop WHERE {'NOT ' * 300}country = 'DE'"):
            with pytest.raises(psycopg.errors.StatementTooComplex):
                c.execute(sql)
        with pytest.raises(psycopg.errors.DatetimeFieldOverflow):
            c.execute("SELECT day, SUM(revenue) FROM shop WHERE day BETWEEN '0001-01-01' AND '9999-12-31' GROUP BY 1")
        assert c.execute("SELECT country, SUM(revenue) FROM shop WHERE country = 'DE' GROUP BY 1").fetchall()[0][0] == "DE"

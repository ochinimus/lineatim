"""Tests of lineatim: python3 tests/test_lineatim.py [NAME ...]   Each one runs in its own process with a time limit."""
import os, re, subprocess, sys, tempfile, textwrap
MOD = os.path.abspath(sys.argv[1] if sys.argv[1:2] and sys.argv[1].endswith(".py") else os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lineatim.py"))
ONLY = [a for a in sys.argv[1:] if not a.endswith(".py")]
HEAD = '''
import sys, os, re, asyncio, inspect, io, threading, time, functools, contextlib, collections
sys.path.insert(0, %r)
import lineatim
LINES = []
def out(s): LINES.append(s)
def snoop(*a, **k):
    k.setdefault("output", out); return lineatim.snoop(*a, **k)
EV = re.compile(r"^(?:\\[(?P<th>[^\\]]*)\\] )?#(?P<n>\\d+) (?P<ev>[a-z ]{1,7})(?:(?P<no>[ \\d]{5}) (?P<text>.*))?$", re.S)
def events(n=None):
    r = []
    for l in LINES:
        assert l.endswith("\\n") and l.count("\\n") == 1, "not exactly one line: %%r" %% l
        m = EV.match(l[:-1]); assert m, "bad line: %%r" %% l
        if n is None or int(m["n"]) == n: r.append((m["ev"].strip(), (m["text"] or "").strip()))
    return r
def kinds(n=None): return [e for e, _ in events(n)]
def has(ev, text, n=None):
    assert (ev, text) in events(n), "missing %%r in\\n%%s" %% ((ev, text), "".join(LINES))
def hasnt(text): assert text not in "".join(LINES), "must not show %%r in\\n%%s" %% (text, "".join(LINES))
def eq(a, b): assert a == b, "%%r is not %%r\\n%%s" %% (a, b, "".join(LINES))
''' % os.path.dirname(MOD)
T = {}
def case(f): T[f.__name__] = textwrap.dedent(f.__doc__); return f

@case
def sync_basic():
    '''
    @snoop()
    def f(a, b=2):
        c = a + b
        c = c * 10
        del b
        return c
    eq(f(1), 30)
    eq(kinds(), ["file", "call", "arg", "arg", "line", "new", "line", "set", "line", "gone", "line", "return", "done"])
    has("call", "def f(a, b=2):"); has("arg", "a = 1"); has("line", "c = a + b"); has("new", "c = 3"); has("set", "c = 30"); has("gone", "b"); has("return", "30")
    '''
@case
def bare_and_alias():
    '''
    import lineatim as pysnooper
    @pysnooper.snoop
    def f(x): return x + 1
    old, sys.stderr = sys.stderr, io.StringIO()
    try: r = f(1)
    finally: got, sys.stderr = sys.stderr.getvalue(), old
    eq(r, 2); assert "x = 1" in got and "return x + 1" in got, got
    eq(f.__name__, "f"); eq(lineatim.__version__, "0.1.0")
    g = pysnooper.snoop(None, ("x",), (), 1, "ZZ ", False, False, (), 50)(lambda x: x)
    '''
@case
def async_function():
    '''
    @snoop()
    async def f(x):
        y = x + 1
        await asyncio.sleep(0.05)
        z = y * 2
        return z
    assert inspect.iscoroutinefunction(f) and asyncio.iscoroutinefunction(f)
    eq(asyncio.run(f(1)), 4)
    eq(kinds(), ["file", "call", "arg", "line", "new", "line", "wait", "back", "line", "new", "line", "return", "done"])
    t = float(re.search(r"after ([\\d.]+) s", dict(events())["back"])[1]); assert 0.04 < t < 1, t
    has("return", "4")
    '''
@case
def many_tasks_keep_apart():
    '''
    @snoop()
    async def f(x):
        a = x
        await asyncio.sleep(0.01 * (3 - x))
        b = a * 10
        await asyncio.sleep(0.01)
        return b
    async def main(): return await asyncio.gather(*(f(i) for i in range(3)))
    eq(asyncio.run(main()), [0, 10, 20])
    for i in range(3):
        k = [e for e in kinds(i + 1) if e != "file"]
        eq(k, ["call", "arg", "line", "new", "line", "wait", "back", "line", "new", "line", "wait", "back", "line", "return", "done"])
        has("arg", "x = %d" % i, i + 1); has("return", str(i * 10), i + 1)
    '''
@case
def with_blocks_overlap_in_tasks():
    '''
    async def f(name, first, second):
        with snoop():
            a = name + "1"
            await asyncio.sleep(first)
            b = name + "2"
            await asyncio.sleep(second)
            c = name + "3"
        d = "outside"
        return c
    async def main(): return await asyncio.gather(f("A", .01, .01), f("B", .02, .05), f("C", .001, .001))
    eq(asyncio.run(main()), ["A3", "B3", "C3"])
    for n in ("A", "B", "C"):
        for i in "123": assert any(t.endswith("'%s%s'" % (n, i)) for e, t in events() if e == "new"), (n + i, "".join(LINES))
    eq(kinds().count("done"), 3); hasnt("= 'outside'"); assert sys.gettrace() is None
    '''
@case
def cancel_and_timeout():
    '''
    log = []
    @snoop()
    async def f():
        try: await asyncio.sleep(10)
        except asyncio.CancelledError: log.append("seen"); raise
        finally: log.append("cleaned")
    async def main():
        t = asyncio.ensure_future(f()); await asyncio.sleep(0.02); t.cancel()
        try: await t
        except asyncio.CancelledError: log.append("out")
        assert t.cancelled()
        try: await asyncio.wait_for(f(), 0.02)
        except asyncio.TimeoutError: log.append("timeout")
    asyncio.run(main())
    eq(log, ["seen", "cleaned", "out", "seen", "cleaned", "timeout"])
    k = kinds(1); assert "failed" in k and k[-1] == "done" and "return" not in k, k
    '''
@case
def exceptions():
    '''
    @snoop()
    def f():
        try: int("x")
        except ValueError: pass
        raise KeyError("boom")
    try: f()
    except KeyError as e: eq(e.args, ("boom",)); assert e.__context__ is None
    else: assert 0
    has("raise", "KeyError: 'boom'"); has("failed", "KeyError: 'boom'"); eq(kinds()[-1], "done"); assert "return" not in kinds()
    LINES.clear()
    @snoop()
    async def g():
        await asyncio.sleep(0); raise OSError("net")
    try: asyncio.run(g())
    except OSError as e: eq(str(e), "net")
    else: assert 0
    has("failed", "OSError: net")
    '''
@case
def return_none_is_no_failure():
    '''
    @snoop()
    def f(): x = 1
    f(); has("return", "None"); has("new", "x = 1"); assert "failed" not in kinds() and "raise" not in kinds()
    LINES.clear()
    @snoop()
    async def g(): await asyncio.sleep(0)
    asyncio.run(g()); has("return", "None"); assert "failed" not in kinds(), LINES
    '''
@case
def generators():
    '''
    @snoop()
    def g(n):
        got = yield n
        try: yield got
        except ValueError: yield "caught"
        return "end"
    assert inspect.isgeneratorfunction(g)
    i = g(5); eq(next(i), 5); eq(i.send("hi"), "hi"); eq(i.throw(ValueError("v")), "caught")
    try: next(i)
    except StopIteration as e: eq(e.value, "end")
    else: assert 0
    has("yield", "5"); has("new", "got = 'hi'"); has("yield", "'hi'"); has("yield", "'caught'"); has("return", "'end'"); eq(kinds().count("next"), 3)
    assert "StopIteration" not in "".join(LINES), "".join(LINES)
    LINES.clear(); i = g(1); next(i); i.close(); assert "closed" in kinds() and "failed" not in kinds(), LINES; eq(kinds()[-1], "done")
    @snoop()
    def d(): r = yield from [1, 2]; return r
    eq(list(d()), [1, 2])
    '''
@case
def async_generators():
    '''
    log = []
    @snoop()
    async def g(n):
        try:
            for i in range(n):
                await asyncio.sleep(0)
                got = yield i * 7
                if got: log.append(got)
        finally: log.append("closed")
    assert inspect.isasyncgenfunction(g)
    async def main():
        eq([x async for x in g(3)], [0, 7, 14])
        a = g(9); eq(await a.asend(None), 0); eq(await a.asend("hey"), 7); await a.aclose()
        b = g(9); await b.asend(None)
        try: await b.athrow(ValueError("t"))
        except ValueError: log.append("thrown")
        else: assert 0
    asyncio.run(main())
    eq(log, ["closed", "hey", "closed", "closed", "thrown"])
    has("yield", "14", 1); hasnt("async_generator_wrapped_value"); assert "wait" in kinds(1) and kinds(1)[-1] == "done", kinds(1)
    assert "failed" not in kinds(1) + kinds(2), "".join(LINES); assert "failed" in kinds(3)
    '''
@case
def await_without_a_pause():
    '''
    async def fast(x): return x + 1
    @snoop()
    async def f():
        a = await fast(1)
        return a
    eq(asyncio.run(f()), 2); assert "wait" not in kinds() and "yield" not in kinds(), LINES; has("new", "a = 2"); hasnt("return x + 1")
    '''
@case
def depth_and_async_children():
    '''
    async def inner(q):
        w = q * 2
        await asyncio.sleep(0)
        return w
    def deep(z): return z
    def mid(z): return deep(z)
    @snoop(depth=2)
    async def f():
        r = await inner(4)
        return mid(r)
    eq(asyncio.run(f()), 8)
    t = "".join(LINES); assert "        w = q * 2" in t, t
    has("new", "w = 8"); has("line", "def mid(z): return deep(z)"); assert "def deep" not in t, t
    '''
@case
def mine_skips_library():
    '''
    import json, textwrap
    def c(x): return json.dumps(x)
    def b(x): return c(x)
    @snoop(mine=True)
    def a(x): return textwrap.dedent(b(x))
    eq(a([1]), "[1]"); t = "".join(LINES)
    assert "def b(x)" in t and "def c(x)" in t and "json" + os.sep not in t and "def dumps" not in t and "def dedent" not in t, t
    '''
@case
def bad_repr():
    '''
    class Bad:
        def __repr__(self): raise ValueError("no")
    class Worse:
        def __repr__(self): raise SystemExit(3)
    class Lines:
        def __repr__(self): return "a\\nb\\x1b[31m\\rc\\u2028d\\x85e"
    @snoop()
    def f(a, b, c): d = a; return b
    r = f(Bad(), Worse(), Lines()); assert type(r) is Worse
    has("arg", "a = <Bad, repr failed: ValueError>"); has("arg", "b = <Worse, repr failed: SystemExit>")
    t = "".join(LINES); assert "\\x1b" not in t and "\\r" not in t and "\\u2028" not in t and "\\x85" not in t, repr(t)
    for l in LINES: eq(len(l.splitlines()), 1)
    '''
@case
def huge_values_are_fast():
    '''
    big = list(range(2_000_000)); text = "x" * 50_000_000; d = {i: big for i in range(200_000)}; me = []; me.append(me)
    @snoop()
    def f(big, text, d, me):
        for i in range(30): j = i
        return j
    t = time.perf_counter(); eq(f(big, text, d, me), 29); t = time.perf_counter() - t
    assert t < 3, "took %.1f s" % t
    assert max(map(len, LINES)) < 400, max(map(len, LINES)); assert "2000000 items" in "".join(LINES), "".join(LINES)[:900]
    '''
@case
def change_in_a_long_value():
    '''
    @snoop()
    def f():
        a = [100000 + i for i in range(15)]
        a[7] = 1
        s = "q" * 300
        return len(a)
    f(); assert any(e == "set" and x.startswith("a = [100000") for e, x in events()), "".join(LINES)
    has("line", "a[7] = 1"); s = [x for e, x in events() if e == "new" and x.startswith("s = ")][0]; assert "\\u2026" in s and len(s) < 120, s
    '''
@case
def secrets():
    '''
    KEY = "sk-live-9f8a7b6c5d"
    class U:
        def __init__(self): self.password = "dbpass77"; self.name = "bob"
    @snoop(watch_explode=("u",))
    def login(password, headers, u, tokens):
        api_key = "sk-live-9f8a7b6c5d"
        url = "https://x/?k=" + api_key + "&p=" + password
        access_token = "eyJhbGciOiJIUzI1NiJ9"
        token = "if"
        dbSecretKey = "zzTop-12345"
        raise RuntimeError("bad login " + url)
    try: login("hunter2222", {"Authorization": "Bearer abcdefghijk", "Accept": "json"}, U(), ["if", "("])
    except RuntimeError as e: assert "hunter2222" in str(e)
    else: assert 0
    for s in ("hunter2222", "sk-live-9f8a7b6c5d", "eyJhbGciOiJIUzI1NiJ9", "zzTop-12345", "abcdefghijk", "dbpass77"): hasnt(s)
    has("arg", "password = <hidden>"); has("new", "api_key = <hidden>"); has("arg", "tokens = ['if', '(']"); has("new", "token = 'if'")
    t = "".join(LINES); assert "'Accept': 'json'" in t and "'bob'" in t and "https://x/?k=<hidden>&p=<hidden>" in t, t
    LINES.clear()
    @snoop()
    def get_secret(): return "topsecretvalue"
    get_secret(); has("return", "<hidden>")
    LINES.clear()
    @snoop(hide=("iban",))
    def h(iban, password): return 1
    h("MD24AG000225100013104168", "hunter2222"); hasnt("MD24"); hasnt("hunter2222")
    LINES.clear()
    @snoop(hide=False)
    def g(password): return password
    g("hunter2222"); has("arg", "password = 'hunter2222'")
    '''
@case
def secret_known_inside_async():
    '''
    @snoop()
    async def f(password):
        await asyncio.sleep(0)
        msg = "pw=" + password
        await asyncio.sleep(0)
        return msg
    eq(asyncio.run(f("hunter2222")), "pw=hunter2222"); hasnt("hunter2222"); has("return", "'pw=<hidden>'")
    '''
@case
def loops():
    '''
    @snoop(loops=2)
    def f():
        t = 0
        for i in range(100):
            t += i
        return t
    eq(f(), 4950); k = kinds(); assert len(LINES) < 22, "".join(LINES); eq(k.count("skipped"), 1); eq(k[-3:], ["skipped", "return", "done"]); has("return", "4950")
    n = int(re.search(r"(\\d+) lines", dict(events())["skipped"])[1]); assert 195 <= n <= 198, n
    '''
@case
def threads():
    '''
    @snoop(thread_info=True)
    def f(n):
        s = 0
        for i in range(20): s += n
        return s
    r = {}
    ts = [threading.Thread(target=lambda n=n: r.__setitem__(n, f(n)), name="T%d" % n) for n in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
    eq(r, {n: 20 * n for n in range(8)}); events()
    for l in LINES: assert re.match(r"\\[T\\d\\] #\\d+ ", l), l
    eq(kinds().count("done"), 8)
    '''
@case
def recursion_and_nested_snoop():
    '''
    @snoop()
    def fact(n): return 1 if n < 2 else n * fact(n - 1)
    eq(fact(5), 120); eq(kinds().count("call"), 5); eq(kinds().count("done"), 5)
    LINES.clear()
    @snoop()
    def low(x): return x + 1
    @snoop(depth=3)
    def top(x): return low(x)
    eq(top(1), 2); eq(sum(1 for e, t in events() if e == "line" and t == "def low(x): return x + 1"), 1); hasnt("wrapper")
    '''
@case
def classes():
    '''
    @snoop()
    class C:
        def a(self, x): return x + 1
        @staticmethod
        def b(x): return x + 2
        @classmethod
        def c(cls, x): return x + 3
        async def d(self, x): await asyncio.sleep(0); return x + 4
        @property
        def e(self): return 5
    c = C(); eq((c.a(1), C.b(1), C.c(1), asyncio.run(c.d(1)), c.e), (2, 3, 4, 5, 5)); assert isinstance(c, C)
    for w in ("def a(self, x): return x + 1", "def b(x): return x + 2", "def c(cls, x): return x + 3"): has("line", w)
    '''
@case
def other_decorators_inside():
    '''
    @snoop()
    @functools.lru_cache(None)
    def f(x):
        y = x * 2
        return y
    eq(f(2), 4); has("new", "y = 4"); n = len(LINES); eq(f(2), 4); eq(len(LINES), n)
    try: snoop()(len)
    except TypeError: pass
    else: assert 0, "len must be refused"
    '''
@case
def old_trace_function_comes_back():
    '''
    seen = []
    def mine(f, e, a): seen.append(e); return None
    @snoop()
    def f(): return 1
    @snoop()
    async def g(): await asyncio.sleep(0); assert sys.gettrace() is not None
    sys.settrace(mine)
    try:
        f(); assert sys.gettrace() is mine; asyncio.run(g()); assert sys.gettrace() is mine
        with snoop(): x = 1
        assert sys.gettrace() is mine
        try:
            with snoop(): raise ValueError
        except ValueError: pass
        assert sys.gettrace() is mine
    finally: sys.settrace(None)
    '''
@case
def tracing_is_off_while_waiting():
    '''
    @snoop()
    async def f():
        await asyncio.sleep(0.05)
    async def main():
        t = asyncio.ensure_future(f()); await asyncio.sleep(0.01); g = sys.gettrace(); await t; return g
    assert asyncio.run(main()) is None
    '''
@case
def no_leaks():
    '''
    import gc, weakref
    class O: pass
    refs = []
    @snoop(depth=2)
    def f():
        o = O(); refs.append(weakref.ref(o)); return 1
    @snoop()
    async def g():
        o = O(); refs.append(weakref.ref(o)); await asyncio.sleep(0)
    @snoop()
    def h():
        o = O(); refs.append(weakref.ref(o)); yield 1; yield 2
    f(); asyncio.run(g()); i = h(); next(i); del i
    try:
        with snoop(): 1 / 0
    except ZeroDivisionError: pass
    gc.collect(); eq([r() for r in refs], [None] * 3)
    '''
@case
def output_targets():
    '''
    import tempfile, pathlib
    p = pathlib.Path(tempfile.mkdtemp()) / "a.log"
    p.write_text("old\\n")
    @lineatim.snoop(p)
    def f(x): return x
    f("\\u0416"); s = p.read_text(encoding="utf-8"); assert s.startswith("old\\n") and "\\u0416" in s, s
    @lineatim.snoop(str(p), overwrite=True)
    def g(x): return x
    g(1); g(2); s = p.read_text(encoding="utf-8"); assert "old" not in s and "x = 1" in s and "x = 2" in s, s
    try: lineatim.snoop(overwrite=True)(f)
    except TypeError: pass
    else: assert 0
    @lineatim.snoop("/no/such/folder/x.log")
    def h(x): return x
    eq(h(3), 3)
    b = io.BytesIO(); w = io.TextIOWrapper(b, encoding="ascii")
    @lineatim.snoop(w)
    def k(x): return x
    eq(k("\\u0416"), "\\u0416"); w.flush(); assert b"u0416" in b.getvalue(), b.getvalue()
    c = io.StringIO(); c.close()
    @lineatim.snoop(c)
    def m(x): return x
    eq(m(4), 4); assert "\\x1b" not in s
    '''
@case
def watch_and_custom_repr():
    '''
    class P:
        __slots__ = ("x",)
        def __init__(self): self.x = 1
    @snoop(watch=("a + 1", "nothere.x"), watch_explode=("d", "p", "l"), custom_repr=((int, lambda v: "INT%d" % v), (lambda v: isinstance(v, float), lambda v: "FL")))
    def f(a, d, p, l):
        d["k"] = 2.5
        p.x = 9
        l.append(3)
        return a
    f(1, {"j": 1}, P(), [7]); t = "".join(LINES)
    for w in ("a + 1 = INT2", "a = INT1", "d['j'] = INT1", "d['k'] = FL", "p.x = INT9", "l[0] = INT7", "l[1] = INT3"): assert w in t, (w, t)
    assert "nothere" not in t
    for n in ("Attrs", "Keys", "Indices", "Exploding"): getattr(lineatim, n)("d", exclude=("j",))
    '''
@case
def normalize_two_runs_are_equal():
    '''
    class K: pass
    @snoop(normalize=True)
    async def f(k): await asyncio.sleep(0.003); return k
    asyncio.run(f(K())); a = [re.sub("#\\\\d+", "#", l) for l in LINES if " file " not in l]; LINES.clear(); keep = [K() for _ in range(50)]
    asyncio.run(f(K())); b = [re.sub("#\\\\d+", "#", l) for l in LINES if " file " not in l]; eq(a, b); hasnt(" at 0x"); assert " s\\n" not in "".join(b), b
    '''
@case
def switched_off_by_environment():
    '''
    os.environ["LINEATIM_DISABLED"] = "1"
    def f(x): return x
    assert snoop()(f) is f and lineatim.snoop(f) is f
    with snoop(): x = 1
    eq(LINES, [])
    '''
@case
def with_block_sync():
    '''
    def f():
        before = 5
        with snoop():
            a = before + 1
            for i in range(2): a += i
        after = 7
        return a
    eq(f(), 7); k = kinds(); assert k[1] == "call" and k[-1] == "done" and "return" not in k, k
    has("arg", "before = 5"); has("new", "a = 6"); has("set", "a = 7"); hasnt("after = 7"); assert sys.gettrace() is None
    '''
@case
def program_is_never_broken():
    '''
    def boom(s): raise RuntimeError("writer broken")
    @lineatim.snoop(output=boom, watch=("1/0",), custom_repr=((lambda v: 1 / 0, repr),))
    def f(x): y = x; return y
    eq(f(1), 1)
    @lineatim.snoop(output=boom)
    async def g(x): await asyncio.sleep(0); return x
    eq(asyncio.run(g(2)), 2)
    with lineatim.snoop(output=boom): z = 3
    '''
@case
def exec_code_without_source():
    '''
    ns = {}; exec("def f(x):\\n    y = x\\n    return y", ns)
    eq(snoop()(ns["f"])(1), 1); has("new", "y = 1"); assert "(no source)" in "".join(LINES)
    '''
@case
def command_line():
    '''
    import subprocess, tempfile
    d = tempfile.mkdtemp(); s = os.path.join(d, "app.py")
    import textwrap; open(s, "w").write(textwrap.dedent("""\\
        import sys, asyncio, threading
        class Shop:
            async def price(self, item):
                await asyncio.sleep(0)
                total = len(item) * 2
                return total
        def other(): return 1
        def work(): inthread = 11
        if __name__ == "__main__":
            print(asyncio.run(Shop().price(sys.argv[1])), other())
            t = threading.Thread(target=work); t.start(); t.join()
            sys.exit(7)
        """))
    run = lambda *a: subprocess.run([sys.executable, lineatim.__file__, *a], capture_output=True, text=True, timeout=60)
    r = run("-f", "price", s, "abc"); eq((r.returncode, r.stdout), (7, "6 1\\n")); assert "total = 6" in r.stderr and "wait" in r.stderr and "def other" not in r.stderr, r.stderr
    r = run("-f", "Shop.price", "-f", "work", s, "abc"); assert "total = 6" in r.stderr and "inthread = 11" in r.stderr, r.stderr
    o = os.path.join(d, "o.log"); r = run("-o", o, s, "abcd"); eq((r.returncode, r.stdout, r.stderr), (7, "8 1\\n", "")); t = open(o).read(); assert "def other" in t and "total = 8" in t, t
    r = run(os.path.join(d, "none.py")); eq(r.returncode, 2); assert "Traceback" not in r.stderr and len(r.stderr.strip().splitlines()) == 1, r.stderr
    eq(run("--version").stdout.strip(), "lineatim 0.1.0")
    b = os.path.join(d, "bad.py"); open(b, "w").write("def f():\\n    raise ValueError('x')\\nf()\\n"); r = run("-o", o, b); eq(r.returncode, 1); assert "ValueError: x" in r.stderr
    '''
@case
def bare_on_methods():
    '''
    old, sys.stderr = sys.stderr, io.StringIO()
    try:
        class C:
            n = 5
            @lineatim.snoop
            def a(self, x): return self.n + x
            @lineatim.snoop
            @classmethod
            def b(cls, x): return cls.n + x
            @staticmethod
            @lineatim.snoop
            def c(x): return x
            @lineatim.snoop
            @functools.lru_cache(None)
            def d(self): return 9
        c = C(); r = (c.a(1), C.b(2), C.c(3), C.d(c), C.d(c)); f = C.__dict__["a"]
    finally: got, sys.stderr = sys.stderr.getvalue(), old
    eq(r, (6, 7, 3, 9, 9)); assert inspect.isfunction(f); eq(got.count(" done "), 4)
    eq(str(inspect.signature(C.a)), "(self, x)")
    '''
@case
def with_inside_a_snooped_function():
    '''
    inner = []
    @snoop()
    def f():
        a = 1
        with lineatim.snoop(output=inner.append):
            b = 2
        with lineatim.snoop(output=inner.append):
            with lineatim.snoop(output=inner.append): c = 3
        d = 4
        return d
    eq(f(), 4); has("new", "a = 1"); has("new", "d = 4"); has("return", "4"); eq(kinds()[-1], "done"); eq(kinds().count("done"), 1)
    t = "".join(inner); assert "b = 2" in t and "c = 3" in t and t.count(" done ") == 3 and "d = 4" not in t, t
    assert sys.gettrace() is None and sys._getframe().f_trace is None
    '''
@case
def secret_at_the_cut():
    '''
    @snoop()
    def f(password, pad):
        a = "x" * pad + password + "y" * 300
        b = [a, {"k": a}]
        c = b"z" * pad + password.encode() + b"z" * 300
        class Q:
            def __repr__(self): return "u" * pad + password + "w" * 300
        q = Q()
        return a
    for pad in range(30, 60):
        LINES.clear(); f("Hunter2-abcdefgh", pad); t = "".join(LINES)
        for i in range(0, 12): assert "Hunter2-abcdefgh"[i:i + 5] not in t, (pad, i, t)
    LINES.clear()
    @snoop(hide=("card number", "PIN"))
    def g(cardNumber, pin, spin): return 1
    g("4111 1111", 1234, 5678); hasnt("4111"); hasnt("1234"); has("arg", "spin = 5678")
    LINES.clear()
    @snoop(hide="iban")
    def h(iban, b): return 1
    h("MD24AG0002", "MD24AG0002"); hasnt("MD24AG0002"); has("arg", "b = '<hidden>'")
    '''
@case
def secrets_in_source_lines():
    '''
    @snoop()
    def f():
        password = "S3cretWord"; user = "bob"
        d = dict(api_key="Key-Value-1", note="fine")
        e = {"access_key": 'Key-Value-2', "ok": "fine2"}
        db_password: str = "Key-Value-3"
        h = {"Authorization": "Bearer " + password}
        return len(d) + len(e)
    eq(f(), 4); t = "".join(LINES); has("line", 'h = {"Authorization": "Bearer " + password}'); has("new", "h = {'Authorization': <hidden>}")
    for w in ("S3cretWord", "Key-Value-1", "Key-Value-2", "Key-Value-3"): assert w not in t, t
    for w in ("bob", "fine", "fine2"): assert w in t, t
    '''
@case
def writer_that_calls_snooped_code():
    '''
    @lineatim.snoop(output=lambda s: None)
    def helper(s): return len(s)
    def w(s): helper(s); LINES.append(s)
    @lineatim.snoop(output=w)
    def f(x): return x
    eq(f(1), 1); has("return", "1")
    with lineatim.snoop(output=w): y = 2
    '''
@case
def cancelled_while_waiting():
    '''
    @snoop()
    async def f():
        a = 1
        await asyncio.sleep(5)
    async def main():
        t = asyncio.ensure_future(f()); await asyncio.sleep(0.01); t.cancel()
        try: await t
        except asyncio.CancelledError: return "ok"
    eq(asyncio.run(main()), "ok"); eq(kinds()[-6:], ["new", "line", "wait", "back", "raise", "failed", "done"][-6:]); has("failed", "CancelledError")
    LINES.clear()
    @snoop()
    def g():
        x = yield 1
    i = g(); next(i)
    try: i.throw(ValueError("in"))
    except ValueError: pass
    else: assert 0
    eq(kinds()[-5:], ["yield", "next", "raise", "failed", "done"])
    '''
@case
def async_with_after_an_error():
    '''
    class M:
        async def __aenter__(self): await asyncio.sleep(0); return self
        async def __aexit__(self, *a): await asyncio.sleep(0); return True
    @snoop()
    async def f():
        async with M(): raise ValueError("inside")
        b = 2
        async with M():
            raise ValueError("again")
        return b
    eq(asyncio.run(f()), 2); assert "failed" not in kinds(), "".join(LINES); has("return", "2"); eq(kinds().count("wait"), 4); eq(kinds().count("back"), 4)
    '''
@case
def outer_close_stops_everything():
    '''
    log = []
    @snoop()
    async def f():
        try: await asyncio.sleep(9)
        finally: log.append("f closed")
    async def outer():
        try: await f()
        finally: log.append("outer closed")
        log.append("NEVER")
    async def main():
        c = outer(); c.send(None); c.close(); return 1
    eq(asyncio.run(main()), 1); eq(log, ["f closed", "outer closed"]); assert "closed" in kinds(), LINES
    LINES.clear()
    @snoop()
    def g():
        try: yield 1
        finally: log.append("g closed")
    def go():
        yield from g(); log.append("NEVER")
    i = go(); next(i); i.close(); eq(log[2:], ["g closed"])
    '''
@case
def generator_moves_to_another_thread():
    '''
    @snoop()
    def g():
        for i in range(4): yield i
    i, r = g(), []
    for k in range(4):
        t = threading.Thread(target=lambda: r.append(next(i))); t.start(); t.join()
    eq(r, [0, 1, 2, 3]); eq(kinds().count("yield"), 4); eq(kinds().count("next"), 3); i.close(); eq(kinds()[-1], "done")
    '''
@case
def one_snoop_object_for_many_tasks():
    '''
    tr = snoop()
    async def f(n, t):
        with tr:
            a = n * 10
            await asyncio.sleep(t)
            b = n * 100
        c = "outside"
    async def main(): await asyncio.gather(f(1, .03), f(2, .01), f(3, .02))
    asyncio.run(main())
    for n in (1, 2, 3): has("new", "a = %d" % (n * 10)); has("new", "b = %d" % (n * 100))
    eq(kinds().count("done"), 3); hasnt("c = 'outside'"); assert sys.gettrace() is None
    '''
@case
def block_at_module_level_shows_only_changes():
    '''
    old = 5; other = "same"
    with snoop():
        old = 6
        fresh = 7
    k = events(); assert ("set", "old = 6") in k and ("new", "fresh = 7") in k, k; assert "arg" not in kinds() and "same" not in "".join(LINES), "".join(LINES)
    eq([t for e, t in k if e == "new"], ["fresh = 7"])
    '''
@case
def custom_repr_for_lists_like_pysnooper():
    '''
    class Big(list): pass
    @snoop(custom_repr=((list, lambda l: "list(size=%d)" % len(l)), (dict, lambda d: 1 / 0)))
    def f(x, y, z): return y
    f(Big([1] * 5), [[1, 2]], {1: 2}); has("arg", "x = list(size=5)"); has("return", "list(size=1)"); has("arg", "z = <dict, repr failed: ZeroDivisionError>")
    '''
@case
def errors_that_cannot_be_printed():
    '''
    class E(Exception):
        def __str__(self): raise RuntimeError("no text")
    class Long(Exception): pass
    @snoop()
    def f(n):
        try: raise E()
        except E: pass
        raise Long("w" * 5_000_000)
    try: f(1)
    except Long: pass
    assert any(t.startswith("E") for e, t in events() if e == "raise") and max(map(len, LINES)) < 1000; eq(kinds()[-2:], ["failed", "done"])
    '''
@case
def errors_are_not_kept_alive():
    '''
    import gc, weakref
    class E(Exception): pass
    ref = []
    @snoop()
    def f():
        try: raise E("x")
        except E as e: ref.append(weakref.ref(e))
        gc.collect(); assert ref[0]() is None, "the error is still held"
        return 1
    eq(f(), 1); assert "failed" not in kinds(), "".join(LINES)
    '''
@case
def deep_nests_are_fast():
    '''
    x = 0
    for _ in range(4): x = [x] * 20
    wide = {i: x for i in range(20)}
    @snoop()
    def f(x, wide):
        for i in range(200): pass
        return 1
    t = time.perf_counter(); f(x, wide); t = time.perf_counter() - t; assert t < 2, t
    '''
@case
def plain_wrapper_around_async():
    '''
    def deco(fn):
        @functools.wraps(fn)
        def w(*a): return fn(*a)
        return w
    def adeco(fn):
        @functools.wraps(fn)
        async def w(*a): await asyncio.sleep(0); return await fn(*a)
        return w
    @snoop()
    @deco
    async def f(x):
        await asyncio.sleep(0); return x + 1
    @snoop()
    @adeco
    async def g(x):
        y = x + 1
        await asyncio.sleep(0); return y
    async def main(): return await f(1), await asyncio.gather(g(1), g(5), g(7))
    eq(asyncio.run(main()), (2, [2, 6, 8])); has("return", "2"); has("new", "y = 6")
    for n in range(1, 5): eq(kinds(n)[-1], "done")
    '''
@case
def context_and_task_are_the_same():
    '''
    import contextvars
    v = contextvars.ContextVar("v", default=0)
    @snoop()
    async def f():
        v.set(7); await asyncio.sleep(0); return asyncio.current_task()
    async def main():
        r = await f(); assert r is asyncio.current_task(); return v.get()
    eq(asyncio.run(main()), 7)
    '''
@case
def changed_middle_of_a_long_text():
    '''
    @snoop()
    def f():
        s = "a" * 500
        s = s[:250] + "b" + s[251:]
        return 1
    f(); eq([e for e in kinds() if e in ("new", "set")], ["new", "set"])
    '''
@case
def depth_does_not_follow_foreign_tasks():
    '''
    async def child(): x = 1; await asyncio.sleep(0); return x
    @snoop(depth=2)
    async def f():
        t = asyncio.ensure_future(child()); r = await t
        return r
    eq(asyncio.run(f()), 1); eq(kinds()[-1], "done"); assert "_run_once" not in "".join(LINES)
    '''
@case
def command_line_main_module():
    '''
    import subprocess, tempfile, textwrap
    d = tempfile.mkdtemp(); s = os.path.join(d, "app.py")
    open(os.path.join(d, "near.py"), "w").write("def helper(x):\\n    y = x + 1\\n    return y\\n")
    open(s, "w").write(textwrap.dedent("""\\
        import pickle, dataclasses, sys, threading, time
        import near
        @dataclasses.dataclass
        class P:
            x: int
        def late():
            time.sleep(0.2); found = near.helper(41); print("late", found)
        def go():
            p = pickle.loads(pickle.dumps(P(3)))
            return p.x
        assert sys.modules["__main__"].P is P
        print(go(), __file__.endswith("app.py"), sys.argv)
        threading.Thread(target=late).start()
        """))
    run = lambda *a: subprocess.run([sys.executable, lineatim.__file__, *a], capture_output=True, text=True, timeout=60)
    r = run("-f", "helper", s, "-x", "1"); eq(r.returncode, 0); assert r.stdout.startswith("3 True [") and "'-x', '1']" in r.stdout and "late 42" in r.stdout, r
    assert "y = 42" in r.stderr and "def go" not in r.stderr, r.stderr
    r = run("--mine", "-f", "go", s); eq(r.returncode, 0); assert "pickle.py" not in r.stderr and "p = P(x=3)" in r.stderr, r.stderr
    b = os.path.join(d, "bad.py"); open(b, "w").write("import sys\\nsys.exit('sorry')\\n"); r = run(b); eq((r.returncode, r.stderr), (1, "sorry\\n"))
    open(b, "w").write("def f(:\\n"); r = run(b); eq(r.returncode, 1); assert "SyntaxError" in r.stderr
    '''
@case
def half_read_async_generator_like_without_snoop():
    '''
    def play(deco, pause):
        log, errors = [], []
        @deco
        async def g(n):
            try:
                for i in range(9): await asyncio.sleep(0); yield i
            except BaseException as e: log.append((n, type(e).__name__)); raise
            finally: await asyncio.sleep(0); log.append((n, "closed"))
        async def main():
            asyncio.get_running_loop().set_exception_handler(lambda l, c: errors.append(c["message"]))
            keep = g("kept"); r = [await keep.asend(None), await keep.asend(None)]
            async for x in g("left"):
                if x == 2: break
            await asyncio.sleep(pause)
            return r
        return asyncio.run(main()), log, errors
    for pause in (0, 0.01):
        eq(play(snoop(), pause), play(lambda f: f, pause))
    eq(kinds().count("call"), kinds().count("done"))
    '''
@case
def no_limit_and_nested_secrets():
    '''
    @snoop(max_variable_length=None)
    def f(x, y, credentials):
        user = credentials["login"]
        return x
    f(list(range(100)), [[[[[[7]]]]]], {"login": "robert-tables"}); t = "".join(LINES)
    assert "98, 99]" in t and "[[[[[[7]]]]]]" in t and "items)" not in t and "robert" not in t, t
    '''
@case
def the_with_line_is_not_repeated():
    '''
    def f():
        for i in range(2):
            with snoop():
                a = i
    f(); eq([e for e in kinds(1) if e != "file"], ["call", "arg", "line", "new", "done"]); eq([e for e in kinds(2) if e != "file"], ["call", "arg", "arg", "line", "set", "done"])
    '''
@case
def timeouts_by_signal_get_through():
    '''
    import signal
    if not hasattr(signal, "setitimer"): sys.exit()
    class Slow:
        def __repr__(self): time.sleep(0.0002); return "slow"
    def ring(*a): raise TimeoutError("too long")
    def before(f, e, a): return None
    signal.signal(signal.SIGALRM, ring)
    @lineatim.snoop(output=lambda s: LINES.append(s) if len(LINES) < 50 else None)
    def f(x):
        n = 0
        while True: n += 1
    for wait in (0.05, 0.011, 0.023, 0.037, 0.041) * 3:
        sys.settrace(before); signal.setitimer(signal.ITIMER_REAL, wait)
        try: f(Slow())
        except TimeoutError as e: eq(str(e), "too long")
        else: assert 0
        finally: g = sys.gettrace(); sys.settrace(None); signal.setitimer(signal.ITIMER_REAL, 0)
        assert g is before, g
    assert not lineatim._RECORDS
    @snoop()
    def h(): return 5
    LINES.clear(); eq(h(), 5); has("return", "5")
    '''
@case
def more_places_for_secrets():
    '''
    import dataclasses, json, types
    @dataclasses.dataclass
    class User:
        name: str
        password: str
    class Conf(dict): pass
    class Conf2(collections.UserDict): pass
    @snoop()
    def f(a, b, c, u, credentials, j, long, d):
        x = credentials["db"]["login"]; headers = {}
        headers["Authorization"] = "Basic Zm9vOmJhcg"
        y = u.password + "!"
        if "guess" == y: pass
        try: password = "same-line-1"; raise ValueError("bad " + password)
        except ValueError: pass
        return x
    S = "Swordfish-%d-xyz"
    f(Conf(password=S % 1), types.MappingProxyType({"api_key": S % 2}), Conf2(secret=S % 3), User("bob", S % 4), {"db": [{"login": 1}, 2] and {"login": S % 5}},
      json.dumps({"user": "ann", "password": S % 6}), json.dumps({"pad": "p" * 30, "password": S % 7, "more": "q" * 400}), collections.defaultdict(str, cookie=S % 8))
    t = "".join(LINES); assert "Swordfish" not in t and "Swordf" not in t and "Zm9v" not in t and "same-line-1" not in t, t
    assert "'bob'" in t and "ann" in t, t
    '''
@case
def with_block_that_ends_in_another_thread():
    '''
    def g():
        with snoop(): a = 1; yield a
        yield 2
    i, r = g(), []
    eq(next(i), 1); t = threading.Thread(target=lambda: (r.append(next(i)), snoop()(lambda x: x)(77))); t.start(); t.join(); eq(r, [2])
    len("x"); (lambda: 1)(); assert sys.gettrace() is None; has("arg", "x = 77"); eq(kinds(1)[-1], "done")
    @snoop()
    def h(): return 5
    eq(h(), 5); has("return", "5"); assert sys.gettrace() is None
    '''
@case
def behaves_like_without_it():
    '''
    import warnings, enum, abc, gc
    def quiet(f): return lineatim.snoop(output=lambda s: None)(f)
    def next_method(d):
        class I:
            n = 0
            def __iter__(self): return self
            @d
            def __next__(self):
                self.n += 1
                if self.n > 3: raise StopIteration
                return self.n
        return list(I())
    def anext_method(d):
        class I:
            n = 0
            def __aiter__(self): return self
            @d
            async def __anext__(self):
                self.n += 1
                if self.n > 3: raise StopAsyncIteration
                return self.n
        async def m(): return [x async for x in I()]
        return asyncio.run(m())
    def never_awaited(d):
        @d
        async def f(): pass
        f(); return 1
    def ignores_exit(d):
        @d
        def g():
            try: yield 1
            except GeneratorExit: yield 2
        i = g(); next(i); i.close()
    def stop_inside(d):
        @d
        def g(): yield 1; raise StopIteration("x")
        return list(g())
    def stop_in_coroutine(d):
        @d
        async def f(): raise StopIteration("x")
        asyncio.run(f())
    def manager(d):
        log = []
        @contextlib.contextmanager
        @d
        def c():
            try: yield 5
            except KeyError as e: log.append(repr(e))
            finally: log.append("out")
        with c(): raise KeyError("k")
        return log
    def manager2(d):
        @contextlib.contextmanager
        @d
        def c(): yield 5
        with c(): raise StopIteration("k")
    def async_manager(d):
        log = []
        @contextlib.asynccontextmanager
        @d
        async def c():
            await asyncio.sleep(0)
            try: yield 5
            except KeyError as e: log.append(repr(e)); await asyncio.sleep(0)
            finally: log.append("out")
        async def m():
            async with c() as x: raise KeyError(x)
        asyncio.run(m()); return log
    def task_group(d):
        if sys.version_info < (3, 11): return 0
        @d
        async def f(n):
            await asyncio.sleep(0.001 * n)
            if n == 2: raise ValueError(n)
            await asyncio.sleep(1); return n
        async def m():
            try:
                async with asyncio.TaskGroup() as g: ts = [g.create_task(f(i)) for i in range(5)]
            except BaseException as e: return repr(e), [t.cancelled() for t in ts]
        return asyncio.run(m())
    def swallowed_cancel(d):
        @d
        async def f():
            try: await asyncio.shield(asyncio.sleep(0.01, "s"))
            except asyncio.CancelledError: return "swallowed"
        async def m():
            t = asyncio.ensure_future(f()); await asyncio.sleep(0); await asyncio.sleep(0); t.cancel(); return await t, t.cancelled()
        return asyncio.run(m())
    def an_enum(d):
        @d
        class E(enum.Enum):
            A = 1
            def up(self): return self.value + 1
        return E.A.up(), list(E)[0].name
    def abstract(d):
        @d
        class B(abc.ABC):
            @abc.abstractmethod
            def f(self): ...
            @property
            def p(self): return 4
            def __new__(cls, *a): return super().__new__(cls)
            def __init_subclass__(cls, **k): cls.sub = 1
            def __eq__(self, o): return True
            def __hash__(self): return 3
        class C(B):
            def f(self): return 2
        try: B()
        except TypeError: return C().f(), C().p, C.sub, C() == 5, hash(C())
    def deep(d):
        @d
        def f(n): return 0 if n == 0 else 1 + f(n - 1)
        return f(150)
    def endless(d):
        @d
        def f(n): return f(n + 1)
        try: f(0)
        except RecursionError: return "RecursionError"
    def arguments(d):
        @d
        def f(a, /, b=2, *args, c, d_=4, **kw): "doc"; return a, b, args, c, d_, kw
        return f(1, 5, 6, 7, c=8, z=9), str(inspect.signature(f)), f.__doc__, f.__name__, f.__module__
    def late_error(d):
        @d
        async def g(): yield 1; raise ValueError("late")
        async def m():
            r = []
            try:
                async for x in g(): r.append(x)
            except ValueError as e: r.append(str(e))
            return r
        return asyncio.run(m())
    def closed_early(d):
        @d
        async def g(): yield 1; yield 2
        async def m():
            a = g(); await a.aclose(); r = [x async for x in a]
            b = g(); await b.__anext__(); await b.aclose()
            try: await b.__anext__()
            except StopAsyncIteration: r.append("stop")
            return r
        return asyncio.run(m())
    def cells_and_locals(d):
        @d
        def f():
            x = 1
            def inner():
                nonlocal x
                x += 10
            inner(); inner(); n = sorted(locals())
            return x, n, [x for x in range(3)], {k: v for k, v in zip("ab", (x, 2))}
        return f()
    def dropped_generator(d):
        log = []
        @d
        def g():
            try: yield 1
            finally: log.append("cleaned")
        i = g(); next(i); del i; return log
    for make in (next_method, anext_method, never_awaited, ignores_exit, stop_inside, stop_in_coroutine, manager, manager2, async_manager, task_group, swallowed_cancel,
                 an_enum, abstract, deep, endless, arguments, late_error, closed_early, cells_and_locals, dropped_generator):
        r = []
        for d in (lambda f: f, quiet):
            with warnings.catch_warnings(record=True) as w:
                warnings.simplefilter("always")
                try: v = make(d)
                except BaseException as e: v = type(e).__name__, str(e)
                gc.collect(); r.append((v, [str(x.message) for x in w]))
        assert r[0] == r[1], (make.__name__, r)
    assert not lineatim._RECORDS and sys.gettrace() is None
    '''
@case
def entered_and_left_from_elsewhere():
    '''
    with contextlib.ExitStack() as stack:
        stack.enter_context(snoop()); a = 1
    assert sys.gettrace() is None and not lineatim._RECORDS
    s = snoop(); s.__enter__(); b = 2; (lambda: s.__exit__(None, None, None))(); assert sys.gettrace() is None and not lineatim._RECORDS and sys._getframe().f_trace is None
    s.__exit__(None, None, None); eq(kinds().count("done"), 2)
    '''
@case
def cached_functions_keep_their_methods():
    '''
    @snoop()
    @functools.lru_cache(None)
    def f(x): return x * 2
    f(1); f(1); eq(f.cache_info().hits, 1); f.cache_clear(); eq(f.cache_info().currsize, 0); eq(f.cache_parameters()["typed"], False)
    @snoop()
    @functools.singledispatch
    def g(x): return "any"
    @g.register(int)
    def _(x): return "int"
    eq((g("a"), g(1)), ("any", "int"))
    '''
def main():
    good, bad = 0, []
    for name, body in T.items():
        if ONLY and name not in ONLY: continue
        d = tempfile.mkdtemp(); p = os.path.join(d, "t_" + name + ".py"); open(p, "w", encoding="utf-8").write(HEAD + body)
        try: r = subprocess.run([sys.executable, p], capture_output=True, text=True, timeout=40, encoding="utf-8", errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"}, cwd=d); ok, why = r.returncode == 0, r.stderr[-1500:]
        except subprocess.TimeoutExpired: ok, why = False, "hung for 40 seconds"
        good += ok; print(("ok      " if ok else "FAILED  ") + name + ("" if ok else "\n" + textwrap.indent(why, "        ")), flush=True)
    n = len(ONLY) or len(T); print(f"PASSED {good} of {n}"); return good != n
if __name__ == "__main__": sys.exit(main())

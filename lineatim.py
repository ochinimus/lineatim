# Built on the idea of PySnooper, Copyright (c) 2019 Ram Rachum and collaborators, MIT
"""lineatim prints, line by line, what a Python function did and how its variables changed.

    import lineatim

    @lineatim.snoop
    async def fetch(url): ...

It works on plain functions, generators, async functions, async generators, classes and with blocks.
"""
import argparse
import collections
import dis
import functools
import inspect
import itertools
import linecache
import os
import re
import signal
import sys
import sysconfig
import threading
import time
import traceback
import types

__version__ = "0.1.0"
__all__ = ["snoop", "Attrs", "Exploding", "Indices", "Keys"]


def _foreign(error):
    """Ctrl-C and what a signal handler raises, like a timeout, can hit us in the middle of our own work. It is meant for
    the program and has to get through. Everything else that goes wrong in here stays in here."""
    if isinstance(error, KeyboardInterrupt):
        return True
    if threading.current_thread() is not threading.main_thread():  # no handler ever runs there
        return False
    handlers = [h for h in map(signal.getsignal, signal.valid_signals()) if callable(h)]
    codes = {getattr(f, "__code__", None) for h in handlers for f in (h, getattr(h, "func", None), getattr(type(h), "__call__", None))}
    trace = error.__traceback__
    while trace:
        if trace.tb_frame.f_code in codes:
            return True
        trace = trace.tb_next
    return False


def _quiet(function, *args):
    """What the function says, or None if it fails."""
    try:
        return function(*args)
    except BaseException as error:
        if _foreign(error):
            raise
        return None


# ---------------------------------------------------------------- secrets

_WORDS = {"password", "passwd", "passphrase", "secret", "secrets", "credential", "credentials", "authorization",
          "cookie", "mnemonic", "apikey"}
_PAIRS = {("api", "key"), ("private", "key"), ("secret", "key"), ("access", "key"), ("seed", "phrase")}
_HUMP = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
# password = "..", password: str = "..", password == "..", "password": "..", x["password"] = "..", get("password", "..")
_ASSIGNED = re.compile(r"""(?<![\w-])(?P<name>[A-Za-z_][\w-]{0,80})(?P<between>(?:["']?\]?\s{0,20}(?::[^=,"'\n]{0,80})?[:=!]=?|["']\s{0,20},)\s{0,20}"""
                       r"""[rRbBuUfF]{0,2})(?P<quote>["'])"""  # every part has a limit: a long text must not make it crawl
                       r"""(?P<value>(?:\\.|(?!(?P=quote))[^\\]){1,5000})(?P=quote)""", re.S)


@functools.lru_cache(4096)
def _words(name):
    return tuple(w.lower() for w in re.split(r"[^A-Za-z0-9]+", _HUMP.sub("_", name)) if w)


class _Secrets:
    """Knows which names hide their value. Remembers the hidden values of one call, to blank them everywhere else."""

    def __init__(self, hide):
        self.on = hide is not False
        extra = () if isinstance(hide, bool) or hide is None else (hide,) if isinstance(hide, str) else hide
        self.extra = [_words(w) for w in extra]
        self.known = set()

    def fresh(self):
        other = _Secrets(self.on)
        other.extra = self.extra
        return other

    def named(self, name, value):
        if not self.on or not isinstance(name, str):
            return False
        words = _words(name)
        if not _WORDS.isdisjoint(words) or not _PAIRS.isdisjoint(zip(words, words[1:])):
            return True
        if any(e and e == words[i:i + len(e)] for e in self.extra for i in range(len(words))):
            return True
        # "token" is also what every parser calls its pieces: hide it only when it looks like a key
        return "token" in words and type(value) in (str, bytes) and len(value) >= 16 and not re.search(
            r"\s" if type(value) is str else rb"\s", value)

    def learn(self, value, level=0):
        if type(value) in _BOXES and level < _LEVELS:  # what is inside {"credentials": {..}} is secret too
            for inner in itertools.islice(value.values() if isinstance(value, dict) else value, 1000):
                self.learn(inner, level + 1)
        if type(value) is bytes:
            value = value.decode("latin-1")
        if type(value) is str and len(value) >= 6:
            self.known |= {value, repr(value)[1:-1]}

    def clean(self, text):
        for value in sorted(self.known, key=len, reverse=True):
            text = text.replace(value, "<hidden>")
        return text

    def clean_code(self, text):
        """Also blanks what a line of code, a repr or JSON says about such a name: password="..", "password": ".."."""
        def blank(m):
            # with what stands between, because in "try: password = .." the first name is "try"
            hit = self.named(m["name"] + m["between"], m["value"]) and not m["value"].endswith(" ")  # "Bearer " + key gives nothing away
            if hit:
                self.learn(m["value"])
            return m["name"] + m["between"] + m["quote"] + ("<hidden>" if hit else m["value"]) + m["quote"]
        if not self.on:
            return text
        return self.clean(_ASSIGNED.sub(blank, text) if "'" in text or '"' in text else text)


# ---------------------------------------------------------------- values

_UNSAFE = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")  # line ends, terminal codes, text direction
_BOXES = {list: "[]", tuple: "()", set: "{}", dict: "{}", frozenset: ("frozenset({", "})"), collections.deque: ("deque([", "])"),
          collections.defaultdict: ("defaultdict({", "})"), collections.OrderedDict: ("OrderedDict({", "})"),
          collections.Counter: ("Counter({", "})")}
_PLAIN = {int, float, complex, bool, type(None)}
_ITEMS, _LEVELS, _PARTS = 20, 4, 200  # per container, deep, and in all: a value may never slow the program down
_STILL = (int, float, complex, bool, str, bytes, type(None), type, types.FunctionType, types.BuiltinFunctionType, types.ModuleType)


def _one_line(text):
    return _UNSAFE.sub(lambda m: repr(m[0])[1:-1] if m[0] < "\u2000" else "\\u%04x" % ord(m[0]), text)


def _cut(text, limit):
    if limit is None or len(text) <= limit:
        return text
    keep = max(limit - 1, 0)
    return text[:keep - keep // 2] + "…" + text[len(text) - keep // 2:]


def _ends(text, limit):
    """A very long text without its middle, which nobody will see, so that searching it stays quick."""
    return text if limit is None or len(text) < 100_000 else text[:50_000] + "…" + text[-50_000:]


def _show(value, options, secrets):
    """The text of a value on one line, not yet cut. Never raises."""
    limit = options.max_variable_length
    left = [_PARTS]

    def leaf(v):
        kind = type(v)
        if kind in _PLAIN:
            return repr(v)
        if kind is not str and kind is not bytes or limit is None or len(v) <= limit:
            return secrets.clean_code(_ends(repr(v), limit))
        half = limit // 2 + 1
        if secrets.on:  # before cutting, or half of a secret stays
            text = secrets.clean_code(_ends(v if kind is str else v.decode("latin-1"), limit))
            v = text if kind is str else text.encode("latin-1", "replace")
        return repr(v[:half])[:-1] + "…" + repr(v[-half:])[1 if kind is str else 2:]

    def walk(v, level, inside):
        left[0] -= 1
        try:
            for condition, function in options.custom_repr:
                if isinstance(v, condition) if isinstance(condition, type) else _quiet(condition, v):
                    return str(function(v))
            kind = type(v)
            if kind in _BOXES:
                start, end = _BOXES[kind]
            elif isinstance(v, dict) and kind.__repr__ is dict.__repr__:  # a subclass that prints like a dict
                start, end = "{}"
            else:
                return leaf(v)
            if not v:
                return {set: "set()", frozenset: "frozenset()"}.get(kind, start + end)
            if id(v) in inside or level == _LEVELS and limit is not None:
                return start + "..." + end
            texts, inside = [], inside | {id(v)}
            for item in itertools.islice(v.items() if isinstance(v, dict) else v, None if limit is None else _ITEMS):
                if limit is not None and left[0] <= 0:
                    break
                if isinstance(v, dict):
                    key, item = item
                    if secrets.named(key, item):
                        secrets.learn(item)
                        texts.append(walk(key, level + 1, inside) + ": <hidden>")
                    else:
                        texts.append(walk(key, level + 1, inside) + ": " + walk(item, level + 1, inside))
                else:
                    texts.append(walk(item, level + 1, inside))
            if len(texts) < len(v):
                texts.append("… (%d items)" % len(v))
            return start + ", ".join(texts) + ("," if kind is tuple and len(v) == 1 else "") + end
        except BaseException as error:  # a broken repr is the program's business, not ours
            if _foreign(error):
                raise
            return "<%s, repr failed: %s>" % (type(v).__name__, type(error).__name__)

    text = secrets.clean(walk(value, 0, frozenset()))
    return _one_line(re.sub(r" at 0x[0-9a-fA-F]+", "", text) if options.normalize else text)


def _error_text(error):
    message = _quiet(str, error)
    return type(error).__name__ + (": " + message if message else "")


# ---------------------------------------------------------------- watching expressions

class _Watch:
    def __init__(self, source, exclude=()):
        self.source, self.exclude = source, (exclude,) if isinstance(exclude, str) else tuple(exclude)
        self.code = compile(source, "<watch>", "eval")
        # so that x stands for "x" but (a + b) for "a + b" in front of [0] or .name
        self.name = source if re.fullmatch(r"[\w.\[\]'\"]+", source) else "(%s)" % source

    def look(self, frame):
        """[(label, name that may mark a secret, value)]"""
        value = eval(self.code, frame.f_globals, frame.f_locals)
        return [(self.source, self.source, value)] + (_quiet(lambda: list(itertools.islice(self.parts(value), 100))) or [])

    def parts(self, value):
        return ()


class Keys(_Watch):
    """The items of a mapping: x['a'] = .."""

    def parts(self, value):
        return ((f"{self.name}[{key!r}]", key, value[key]) for key in list(itertools.islice(value, 200)) if key not in self.exclude)


class Indices(_Watch):
    """The items of a sequence: x[0] = .."""

    def parts(self, value):
        return ((f"{self.name}[{i}]", None, value[i]) for i in range(len(value)) if i not in self.exclude)


class Attrs(_Watch):
    """The attributes of an object: x.name = .."""

    def parts(self, value):
        slots = (getattr(c, "__slots__", ()) for c in type(value).__mro__)
        names = list(getattr(value, "__dict__", ())) + [n for s in slots for n in ((s,) if isinstance(s, str) else s)]
        for name in dict.fromkeys(names):
            if name not in self.exclude and name not in ("__dict__", "__weakref__") and hasattr(value, name):
                yield f"{self.name}.{name}", name, getattr(value, name)


class Exploding(_Watch):
    """Keys, Indices or Attrs, whatever fits the value."""

    def parts(self, value):
        abc = collections.abc
        kind = Keys if isinstance(value, abc.Mapping) else Indices if isinstance(value, abc.Sequence) else Attrs
        return () if isinstance(value, (str, bytes)) else kind.parts(self, value)


# ---------------------------------------------------------------- writing

_LOCK = threading.RLock()  # reentrant: a writer of the user may itself call a snooped function
_COLORS = {"call": 36, "arg": 34, "new": 32, "set": 33, "gone": 31, "wait": 35, "back": 35, "yield": 36, "next": 36,
           "raise": 31, "return": 32, "failed": 31, "closed": 33}


class _Writer:
    def __init__(self, output, overwrite, color):
        self.is_path = isinstance(output, (str, os.PathLike))
        if overwrite and not self.is_path:
            raise TypeError("overwrite=True needs a path as output")
        self.output, self.color, self.mode, self.file_shown = output, color, "w" if overwrite else "a", None

    def colored(self):
        if self.color is not None:
            return self.color
        isatty = getattr(sys.stderr if self.output is None else self.output, "isatty", None)
        return isatty is not None and "NO_COLOR" not in os.environ and bool(_quiet(isatty))

    def put(self, head, number, event, line, level, text, path):
        def full(event, line, level, text):
            word, mark = "%-7s" % event, "#%d" % number
            if self.colored():
                word = "\x1b[%dm%s\x1b[0m" % (_COLORS.get(event, 90), word)
                mark = "\x1b[%dm%s\x1b[0m" % (31 + (number + 4) % 6, mark)  # calls that run at once, told apart
            return f"{head}{mark} {word}{line or '':>5} {'    ' * level}{text}".rstrip() + "\n"
        with _LOCK:
            if path != self.file_shown:
                self.file_shown = path
                _quiet(self.send, full("file", "", 0, _one_line(path)))
            _quiet(self.send, full(event, line, level, text))  # a writer that fails must not stop the program

    def send(self, text):
        if self.is_path:
            mode, self.mode = self.mode, "a"
            with open(self.output, mode, encoding="utf-8", errors="backslashreplace") as f:
                f.write(text)
        elif callable(self.output):
            self.output(text)
        else:
            stream = sys.stderr if self.output is None else self.output
            try:
                stream.write(text)
            except UnicodeEncodeError:
                code = getattr(stream, "encoding", None) or "ascii"
                stream.write(text.encode(code, "backslashreplace").decode(code))


# ---------------------------------------------------------------- one call and its frames

_NUMBERS = itertools.count(1)
_RECORDS = {}  # frame: _Record. For all threads, because a generator may go on in another thread
_PICKED = None  # command line only: frame -> options, or None
_OWN_FILE = os.path.normcase(os.path.abspath(__file__))
_LIBRARY = tuple({os.path.normcase(os.path.realpath(p)) + os.sep for p in map(sysconfig.get_path, ("stdlib", "platstdlib", "purelib", "platlib")) if p})


@functools.lru_cache(4096)
def _users_own(path):
    if path.startswith("<") or os.path.normcase(os.path.abspath(path)) == _OWN_FILE:
        return False
    full = os.path.normcase(os.path.realpath(path))
    return not full.startswith(_LIBRARY) and "site-packages" not in full and "dist-packages" not in full


class _Hub:
    """sys.settrace belongs to a whole thread, but coroutines take turns on it. So nobody else touches it: the first
    user of a thread switches it on, the last one puts back what was there."""

    def __init__(self):
        self.users, self.before, self.lost = 0, None, False
        self.waiting = []  # calls whose function has not started yet

    def on(self):
        self.users += 1
        if self.users == 1:
            self.before, self.lost = sys.gettrace(), False
            sys.settrace(_dispatch)
        return self

    def off(self):
        self.users -= 1
        if self.users == 0 and _LOCAL.__dict__.get("hub") is self:  # else another thread, see _dispatch
            self.put_back()

    def put_back(self):
        before, self.before = self.before, None
        if sys.gettrace() is _dispatch or self.lost and sys.gettrace() is None:
            sys.settrace(before)


_LOCAL = threading.local()


def _hub():
    try:
        return _LOCAL.hub
    except AttributeError:
        _LOCAL.hub = _Hub()
        return _LOCAL.hub


class _Call:
    """One snooped call, or one with block."""

    def __init__(self, options, code=None):
        self.options, self.code, self.secrets = options, code, options.secrets.fresh()
        self.number, self.root, self.ended, self.frames, self.gives = None, None, False, [], False

    def begin(self, frame, level=0):
        if self.number is None:
            self.number, self.started = next(_NUMBERS), time.perf_counter()
            self.head = self.options.prefix + ("[%s] " % threading.current_thread().name if self.options.thread_info else "")
        record = _RECORDS[frame] = _Record(self, frame, level)
        self.frames.append(frame)
        self.root = self.root or record
        return record

    def follows(self, level, code):
        o = self.options
        if o.mine:
            return _users_own(code.co_filename) and (o.depth <= 1 or level < o.depth)
        return level < o.depth and code.co_filename != __file__

    def on(self):
        hub = _hub().on()
        if self.root is None:
            hub.waiting.append(self)

    def off(self):
        hub = _hub()
        if self in hub.waiting:
            hub.waiting.remove(self)
        hub.off()

    def close(self, error=None):
        """The end, also when no event told it: a generator that was thrown away, or a timeout that hit lineatim itself."""
        if self.root and not self.ended:
            _quiet(self.root.end, "closed" if error is None else "failed", "" if error is None else self.root.error_text(error))
        for frame in self.frames:
            _RECORDS.pop(frame, None)
        self.frames.clear()

    def __enter__(self):
        return self

    def __exit__(self, kind, error, _):
        self.close(None if kind is GeneratorExit else error)


def _pause(code, at):
    """Why a frame that gives back control is not finished: "yield", "wait" or None. The bytecode tells, every version in its way."""
    ops, name = code.co_code, lambda i: dis.opname[ops[i]] if 0 <= i < len(ops) else ""
    if sys.version_info < (3, 11):
        if name(at + 2) == "YIELD_FROM" and name(at) != "YIELD_FROM":
            return "wait" if code.co_flags & (inspect.CO_COROUTINE | inspect.CO_ASYNC_GENERATOR) else "yield"
        return "yield" if name(at) == "YIELD_VALUE" else None
    if name(at) == "RESUME":  # 3.13 already stands on the next instruction
        at -= 2
    if name(at) != "YIELD_VALUE":
        return None
    at -= 2
    while name(at) in ("CACHE", "EXTENDED_ARG"):
        at -= 2
    if code.co_flags & inspect.CO_COROUTINE or code.co_flags & inspect.CO_ASYNC_GENERATOR and name(at) == "SEND":
        return "wait"
    return "yield"


class _Record:
    """What is known about one frame."""

    def __init__(self, call, frame, level):
        self.call, self.level, self.code, self.path = call, level, frame.f_code, frame.f_code.co_filename
        self.shown, self.same, self.runs, self.skipped = {}, {}, collections.Counter(), 0
        self.paused, self.error, self.error_at, self.error_line, self.indent, self.block = None, None, None, None, 0, None
        self.shown_last, self.sources = True, {}

    def say(self, event, text="", line=None):
        c = self.call
        c.options.writer.put(c.head, c.number, event, line, self.level, text, self.path)

    def value(self, value, name=None):
        secrets = self.call.secrets
        if secrets.named(name, value):
            secrets.learn(value)
            return "<hidden>"
        return _show(value, self.call.options, secrets)

    def cut(self, text):
        return _cut(text, self.call.options.max_variable_length)

    def error_text(self, error):
        limit = self.call.options.max_variable_length
        return _cut(_one_line(self.call.secrets.clean_code(_ends(_error_text(error), limit))), None if limit is None else max(300, limit))

    def source(self, frame, line):
        secrets = self.call.secrets
        if line not in self.sources:
            text = linecache.getline(self.path, line, frame.f_globals).rstrip() or " " * self.indent + "(no source)"
            text = text.lstrip() if text[:self.indent].strip() else text[self.indent:]
            self.sources[line] = _one_line(secrets.clean_code(text.expandtabs(4)))
        return secrets.clean(self.sources[line])

    def start(self, frame, block=False):
        line = frame.f_lineno
        self.block = line if block else None  # the line of the with
        read = functools.partial(linecache.getline, self.path, module_globals=frame.f_globals)
        if not block:  # past the decorators
            for n in range(line, line + 100):
                if re.match(r"\s*(async\s+)?def\b", read(n)):
                    line = n
                    break
        text = read(line)
        self.indent = len(text) - len(text.lstrip())
        self.say("call", self.source(frame, line), line)
        c, found = self.code, self.look(frame)
        given = c.co_argcount + c.co_kwonlyargcount + bool(c.co_flags & inspect.CO_VARARGS) + bool(c.co_flags & inspect.CO_VARKEYWORDS)
        silent = block and frame.f_locals is frame.f_globals  # a module has too many names to list
        order = list(found) if block else sorted(found, key=lambda n: c.co_varnames.index(n) if n in c.co_varnames[:given] else given)
        for label in order:
            text = self.note(label, *found[label])
            if not silent:
                self.say("arg", f"{label} = {self.cut(text)}")

    def look(self, frame):
        found = {n: (n, v) for n, v in list(frame.f_locals.items()) if not n.startswith(".")}
        for watch in self.call.options.watches:
            for label, name, value in _quiet(watch.look, frame) or ():
                found[label] = name, value
        return found

    def note(self, label, name, value):
        """Remembers the value. Returns its text if that is new, else None."""
        if type(value) in _STILL:
            if label in self.same and self.same[label] is value:
                return None
            self.same[label] = value
        else:
            self.same.pop(label, None)
        text = self.value(value, name)
        # the text of a long string leaves out its middle, so its hash has a say too
        mark = (text, hash(value)) if type(value) in (str, bytes) else text
        if self.shown.get(label) == mark:
            return None
        self.shown[label] = mark
        return text

    def changes(self, frame):
        found = self.look(frame)
        for label in [x for x in self.shown if x not in found]:
            del self.shown[label]
            self.same.pop(label, None)
            self.say("gone", label)
        for label, (name, value) in found.items():
            event = "set" if label in self.shown else "new"
            text = self.note(label, name, value)
            if text is not None:
                self.say(event, f"{label} = {self.cut(text)}")

    def line(self, frame):
        o, line = self.call.options, frame.f_lineno
        echo, self.error_line = self.error_line == line, None
        if echo or line == self.block:  # Python comes by once more to clean up: after an error, or to leave the with
            return
        self.error_at = None
        self.runs[line] += 1
        many = o.loops is not None and self.runs[line] > o.loops
        if not many or not self.skipped or self.shown_last:
            self.changes(frame)
        self.shown_last = not many
        if many:
            self.skipped += 1
            return
        since = "+%.3f " % (time.perf_counter() - self.call.started) if o.relative_time else ""
        self.say("line", since + self.source(frame, line), line)

    def went_wrong(self, frame, error):
        self.error_at, self.error_line = frame.f_lasti, frame.f_lineno
        if isinstance(error, (StopIteration, StopAsyncIteration, GeneratorExit)):  # everyday messengers, no trouble
            self.error = "", type(error), id(error), self.error_text(error)
            return
        old, self.error = self.error, ("failed", type(error), id(error), "")
        self.changes(frame)  # first, it may bring a secret that the message repeats
        text = self.error_text(error)
        self.error = "failed", type(error), id(error), text  # only its text: holding the error would keep its frames alive
        if old != self.error:  # else the same one on its way out
            self.say("raise", text, frame.f_lineno)

    def stop(self, frame, value):
        """The frame gives back control: a pause, a value, or the end. Returns True at the end."""
        thrown = self.error_at is not None and self.error_at == frame.f_lasti and value is None
        why = None if thrown else _pause(self.code, frame.f_lasti)
        if why is None:
            returned = not thrown and "RETURN" in dis.opname[self.code.co_code[frame.f_lasti]]
            self.changes(frame)
            if returned:
                self.end("return", self.cut(self.value(value, self.code.co_name)))
            else:
                _, kind, _, text = self.error or ("", None, 0, "")
                self.end(*("closed", "") if kind is GeneratorExit else ("failed", text))
            return True
        self.paused, self.since = why, time.perf_counter()
        if why == "wait":
            self.say("wait")
        elif not self.call.gives or self.level:  # else the wrapper of the async generator has the real value
            wrapped = self.code.co_flags & inspect.CO_ASYNC_GENERATOR
            self.say("yield", "" if wrapped else self.cut(self.value(value)))

    def go_on(self):
        if self.paused == "wait":
            self.say("back", "" if self.call.options.normalize else "after %.3f s" % (time.perf_counter() - self.since))
        elif self.paused:
            self.say("next")

    def end(self, event, text):
        if self.skipped:
            self.say("skipped", "%d lines" % self.skipped)
        if event:
            self.say(event, text)
        if self is self.call.root:
            self.call.ended = True
            self.say("done", "" if self.call.options.normalize else "%.3f s" % (time.perf_counter() - self.call.started))


def _new_record(frame):
    """A frame nobody knows yet: is it one we want?"""
    code = frame.f_code
    waiting = _hub().waiting
    for call in reversed(waiting):
        if call.code is code:
            waiting.remove(call)
            return call.begin(frame)
    parent = _RECORDS.get(frame.f_back)
    if parent is not None and parent.call.follows(parent.level + 1, code):
        return parent.call.begin(frame, parent.level + 1)
    options = _PICKED and _PICKED(frame)
    return _Call(options).begin(frame) if options else None


def _dispatch(frame, event, arg):
    """The only trace function. It gives up on a frame rather than let an error of its own reach the program."""
    record = _RECORDS.get(frame)
    try:
        if event == "call":
            if record is not None:
                record.go_on()
                return _dispatch
            hub = _hub()
            if hub.users <= 0 and not _PICKED:  # a with block ended in another thread, which cannot switch off this one
                hub.put_back()
                return None
            record = _new_record(frame)
            if record is None:
                return None  # not ours: Python does not call again for its lines
            record.start(frame)
        elif record is None:
            return None
        elif event == "line":
            record.line(frame)
        elif event == "exception":
            record.went_wrong(frame, arg[1])
        elif event == "return" and record.stop(frame, arg) and record.block is None:
            _RECORDS.pop(frame, None)
            if _PICKED and record is record.call.root:
                record.call.close()
        return _dispatch
    except BaseException as error:
        _RECORDS.pop(frame, None)
        if _foreign(error):
            _hub().lost = True  # Python takes the trace function away when it raises
            raise
        return None


# ---------------------------------------------------------------- running a function under the snoop

def _steps(call, inner):
    """Drives a generator or a coroutine. The snoop is on only while it runs, never while it waits."""
    move, gift = inner.send, None
    while True:
        call.on()
        try:
            value = move(gift)
        except StopIteration as stop:
            return stop.value
        finally:
            gift = None
            call.off()
        try:
            gift = yield value
            move = inner.send
        except GeneratorExit:
            call.on()
            try:
                inner.close()
            finally:
                call.off()
            raise
        except BaseException as error:
            move, gift = inner.throw, error


@types.coroutine
def _awaited_steps(call, inner):
    return (yield from _steps(call, inner))


async def _run_coroutine(call, inner):
    with call:
        return await _awaited_steps(call, inner)


def _run_generator(call, inner):
    with call:
        return (yield from _steps(call, inner))


def _wrap(options, function):
    code = getattr(inspect.unwrap(function), "__code__", None)
    if not isinstance(code, types.CodeType):
        raise TypeError("lineatim can only snoop on functions written in Python, not on %r" % (function,))

    # A wrapper of the same kind as the function, so that inspect and every framework see no difference.
    if inspect.iscoroutinefunction(function):
        async def wrapper(*args, **kwargs):
            return await _run_coroutine(_Call(options, code), function(*args, **kwargs))
    elif inspect.isasyncgenfunction(function):
        async def wrapper(*args, **kwargs):
            call, inner = _Call(options, code), function(*args, **kwargs)
            move, gift, hooks, call.gives = inner.asend, None, sys.get_asyncgen_hooks(), True
            with call:
                # The event loop closes every generator it knows. It may know only this one, or both get closed at once.
                sys.set_asyncgen_hooks(None, None)
                try:
                    step = move(gift)
                finally:
                    sys.set_asyncgen_hooks(*hooks)
                while True:
                    try:
                        value = await _awaited_steps(call, step or move(gift))
                    except StopAsyncIteration:
                        return
                    finally:
                        step = gift = None
                    if call.root:  # only here the value can be read, the frame gives it out wrapped
                        _quiet(lambda: call.root.say("yield", call.root.cut(call.root.value(value))))
                    try:
                        gift = yield value
                        move = inner.asend
                    except GeneratorExit:
                        await _awaited_steps(call, inner.aclose())
                        raise
                    except BaseException as error:
                        move, gift = inner.athrow, error
    elif inspect.isgeneratorfunction(function):
        def wrapper(*args, **kwargs):
            return (yield from _run_generator(_Call(options, code), function(*args, **kwargs)))
    else:
        def wrapper(*args, **kwargs):
            call = _Call(options, code)
            with call:
                call.on()
                try:
                    result = function(*args, **kwargs)
                finally:
                    call.off()
            if call.root is None:  # a plain function around an async one or a generator: that has not started yet
                for kind, run in ((types.CoroutineType, _run_coroutine), (types.GeneratorType, _run_generator)):
                    if type(result) is kind:
                        return run(call, result)
            return result
    functools.update_wrapper(wrapper, function)
    for name in dir(function):  # what is not in its __dict__, like cache_clear of lru_cache
        if not hasattr(wrapper, name):
            _quiet(lambda: setattr(wrapper, name, getattr(function, name)))
    return wrapper


class _Snoop:
    def __init__(self, output=None, watch=(), watch_explode=(), depth=1, prefix="", overwrite=False, thread_info=False,
                 custom_repr=(), max_variable_length=100, normalize=False, relative_time=False, color=None, *,
                 mine=False, loops=None, hide=True):
        many = lambda x: (x,) if isinstance(x, (str, _Watch)) else tuple(x)
        self.writer = _Writer(output, overwrite, color)
        self.watches = [w if isinstance(w, _Watch) else _Watch(w) for w in many(watch)] + [
            w if isinstance(w, _Watch) else Exploding(w) for w in many(watch_explode)]
        custom_repr = tuple(custom_repr)
        if len(custom_repr) == 2 and not isinstance(custom_repr[0], (tuple, list)):
            custom_repr = (custom_repr,)
        self.depth, self.prefix, self.thread_info, self.custom_repr = depth, prefix, thread_info, custom_repr
        self.max_variable_length, self.normalize, self.relative_time = max_variable_length, normalize, relative_time
        self.mine, self.loops, self.secrets = mine, loops, _Secrets(hide)
        self.disabled, self.blocks = bool(os.environ.get("LINEATIM_DISABLED")), []

    def __call__(self, target):
        if self.disabled:
            return target
        if isinstance(target, (staticmethod, classmethod)):
            return type(target)(_wrap(self, target.__func__))
        if not isinstance(target, type):
            return _wrap(self, target)
        for name, member in list(vars(target).items()):
            plain = getattr(member, "__func__", member) if isinstance(member, (staticmethod, classmethod)) else member
            if isinstance(plain, types.FunctionType) or hasattr(plain, "__wrapped__") and callable(plain):
                if isinstance(getattr(inspect.unwrap(plain), "__code__", None), types.CodeType):
                    setattr(target, name, self(member))
        return target

    def __enter__(self):
        if not self.disabled:
            frame, call = sys._getframe(1), _Call(self)
            # the frame may be snooped already: its record rests until the end of the block
            self.blocks.append((frame, call, _RECORDS.get(frame), frame.f_trace, _hub().on()))
            frame.f_trace = _dispatch
            record = call.begin(frame)
            _quiet(record.start, frame, True)
        return self

    def __exit__(self, *_):
        if self.disabled or not self.blocks:
            return
        # Tasks may share this object and leave in any order, so look for the caller's block. Things like
        # contextlib.ExitStack enter and leave from places of their own: then it is the last one.
        caller = sys._getframe(1)
        here = [i for i, block in enumerate(self.blocks) if block[0] is caller]
        frame, call, before, old_trace, hub = self.blocks.pop(here[-1] if here else -1)
        try:
            if not call.ended:  # it has, if the frame that entered is gone
                _quiet(call.root.changes, frame)
                _quiet(call.root.end, None, "")
            call.close()
            if before is not None:
                _quiet(before.changes, frame)
                _RECORDS[frame] = before
        finally:
            frame.f_trace = old_trace
            hub.off()


def snoop(*args, **options):
    """Decorator or with block: prints every line that runs and every variable that changes.

    output              None: standard error. A path, a function that takes text (output=..), or an object with write()
    watch               expressions to follow, "foo.bar" or ("foo.bar", "x[3]")
    watch_explode       the same, with every key, item or attribute shown
    depth               2: also the functions it calls, 3: also those they call ..
    prefix              text in front of every line
    overwrite           empty the file first
    thread_info         show the name of the thread
    custom_repr         ((type or test, function), ..) for values you want to see your way
    max_variable_length 100, None: no limit
    normalize           leave out times and addresses, to compare two runs
    relative_time       seconds since the start on every line
    color               None: only on a terminal
    mine                follow every call into your own files, never into libraries
    loops               show a line at most so many times per call
    hide                True: hide passwords and keys. ("iban",) adds names, False shows everything
    """
    alone = args[0] if len(args) == 1 and not options else None
    if isinstance(alone, (type, staticmethod, classmethod)) or hasattr(alone, "__wrapped__") or (
            isinstance(alone, types.FunctionType) and alone.__name__ != "<lambda>"):
        return _Snoop()(alone)  # @snoop without brackets
    return _Snoop(*args, **options)


snoop.__signature__ = inspect.signature(_Snoop)


# ---------------------------------------------------------------- command line

def main(argv=None):
    global _PICKED
    p = argparse.ArgumentParser(prog="lineatim", description="Runs a Python script and prints, line by line, what its functions did.")
    p.add_argument("-f", metavar="NAME", action="append", default=[], help="snoop on this function or Class.method (default: all functions of the script)")
    p.add_argument("-o", metavar="FILE", help="write to this file instead of standard error")
    p.add_argument("--depth", type=int, default=1, help="also show the functions it calls, N - 1 levels down")
    p.add_argument("--mine", action="store_true", help="follow every call into your own files")
    p.add_argument("--loops", type=int, metavar="N", help="show a line at most N times per call")
    p.add_argument("--no-hide", action="store_true", help="show passwords and keys too")
    p.add_argument("--version", action="version", version="lineatim " + __version__)
    p.add_argument("script")
    p.add_argument("args", nargs=argparse.REMAINDER)
    a = p.parse_args(argv)
    path = os.path.abspath(a.script)
    try:
        with open(path, "rb") as f:
            source = f.read()
    except OSError as error:
        print("lineatim: cannot read %s: %s" % (a.script, error.strerror), file=sys.stderr)
        return 2
    options = _Snoop(a.o, depth=a.depth, mine=a.mine, loops=a.loops, hide=not a.no_hide)

    def picked(frame):
        code = frame.f_code
        if not a.f:
            return options if code.co_filename == path and not code.co_name.startswith("<") else None
        if code.co_name not in names or not _users_own(code.co_filename):
            return None
        full = getattr(code, "co_qualname", None)  # from 3.11 on, before that the first argument has to tell the class
        if full is None:
            first = frame.f_locals.get(code.co_varnames[0]) if code.co_argcount else None
            full = (first if isinstance(first, type) else type(first)).__name__ + "." + code.co_name
        return options if any(full == n or full.endswith("." + n) or n == code.co_name for n in a.f) else None

    names = {n.rpartition(".")[2] for n in a.f}
    module = types.ModuleType("__main__")
    module.__file__, module.__builtins__ = path, __builtins__
    before = sys.argv, sys.path[:], sys.modules.get("__main__")
    sys.argv, sys.path[:1], sys.modules["__main__"] = [a.script] + a.args, [os.path.dirname(path)], module
    _PICKED, hub = picked, None
    try:
        code = compile(source, path, "exec")
        threading.settrace(_dispatch)
        hub = _hub().on()
        exec(code, module.__dict__)
        result = 0
    except SystemExit as stop:
        result = stop.code
        if result is not None and not isinstance(result, int):
            print(result, file=sys.stderr)
            result = 1
    except BaseException as error:
        trace = error.__traceback__.tb_next  # without our own line
        traceback.print_exception(type(error), error, trace)
        result = 1
    finally:
        if hub:
            hub.off()
        for thread in threading.enumerate():  # like Python itself, wait for the others
            if thread is not threading.current_thread() and not thread.daemon:
                thread.join()
        threading.settrace(None)
        _PICKED = None
        sys.argv, sys.path[:], sys.modules["__main__"] = before
    return result or 0


if __name__ == "__main__":
    sys.exit(main())

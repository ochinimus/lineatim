[![by ochinimus](https://img.shields.io/badge/by-ochinimus-FF5A4F?style=for-the-badge&labelColor=2B0F2E)](https://ochinimus.app)

# lineatim

See what a Python function did, line by line, and how its variables changed. Async functions too.

*lineatim* is Latin for line by line.

Two calls of the same async function, running at the same time:

```
$ python shop.py
#1 file         shop.py
#1 call       9 async def fetch(url, api_key):
#1 arg          url = '/cart'
#1 arg          api_key = <hidden>
#1 line      10     head = {"Authorization": "Bearer " + api_key}
#1 new          head = {'Authorization': <hidden>}
#1 line      11     size = await get(url)
#1 wait
#2 call       9 async def fetch(url, api_key):
#2 arg          url = '/user'
#2 arg          api_key = <hidden>
#2 line      10     head = {"Authorization": "Bearer " + api_key}
#2 new          head = {'Authorization': <hidden>}
#2 line      11     size = await get(url)
#2 wait
#2 back         after 0.100 s
#2 new          size = 5
#2 line      12     return size * 2
#2 return       10
#2 done         0.101 s
#1 back         after 0.201 s
#1 new          size = 5
#1 line      12     return size * 2
#1 return       10
#1 done         0.202 s
```

One decorator, no debugger, no `print`. Every call has its own number, so tasks that run at the same time stay readable. `wait` and `back` show where an await paused and for how long.

One Python file, no packages. Python 3.9 to 3.14.

## Install

```
pip install git+https://github.com/ochinimus/lineatim
```

## Use

```python
import lineatim

@lineatim.snoop
async def fetch(url):
    ...
```

It works on functions, generators, async functions, async generators and whole classes. For a few lines only:

```python
with lineatim.snoop():
    total = price * count
    total += shipping
```

Or leave the code alone and name the function on the command line:

```
lineatim -f fetch shop.py
lineatim -f Shop.price -o trace.log shop.py
```

## Options

```python
@lineatim.snoop("trace.log")              # a file instead of the terminal
@lineatim.snoop(watch=("self.x", "a + b"))  # follow expressions
@lineatim.snoop(watch_explode=("order",)) # every key, item or attribute of it
@lineatim.snoop(depth=2)                  # the functions it calls too
@lineatim.snoop(mine=True)                # every call into your own files, never into libraries
@lineatim.snoop(loops=3)                  # a line at most 3 times, the rest is counted
@lineatim.snoop(normalize=True)           # no times, no addresses: compare two runs with diff
```

`help(lineatim.snoop)` lists the rest. Set `LINEATIM_DISABLED=1` and every snoop does nothing.

## Passwords and keys

Values of names like `password`, `api_key`, `secret` or `Authorization` are shown as `<hidden>`, and once such a text is known it is blanked in the rest of that call: in other variables, error messages and return values. `hide=("iban",)` adds names, `hide=False` turns it off.

It is a help, not a guarantee. A secret in a variable called `x` is shown. Read a trace before you send it to somebody.

## Coming from PySnooper

PySnooper is archived and refuses async functions. Change one line and keep the rest:

```python
import lineatim as pysnooper
```

`snoop` takes the same arguments in the same order. Two differences: the output looks different, and a function that receives the text has to be named, `snoop(output=my_function)`.

## Good to know

- Long values are cut: 100 characters, 20 items, 4 levels. A change behind that is not seen. `max_variable_length=None` shows everything.
- It uses `sys.settrace`, like debuggers and coverage tools. While a snooped function runs, they do not see its lines. After it they go on.
- An async function or a generator that is called with wrong arguments complains when it starts, not at the call. Every decorator of this kind does that.
- It slows down the function you snoop on. Take it out when you are done.

## Tests

```
python3 tests/test_lineatim.py
```

## Origin

Built on the idea of [PySnooper](https://github.com/cool-RR/PySnooper) by Ram Rachum and collaborators, MIT. The code is new.

MIT, see [LICENSE](LICENSE).

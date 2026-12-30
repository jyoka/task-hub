"""The warm Python of tests/fast.py: python3 fast_zygote.py <socket> <a file whose imports to load>

It runs each script it is asked for in a fork of itself, so only Python's start-up is saved. What the script could notice
is kept as python3 has it:

- only the modules named at the top of the given file (bin/task_hub.py) and the few below are loaded beforehand. A
  submodule loaded here (urllib.request) would hide that the script forgot to import it
- fast.py starts several of these, each by exec, so each has its own hash seed, and gives a test's `bin/task` commands to
  them in turn: two commands never agree on hash() or on the order of a set by chance
- a script ends by Python's own end (atexit, open files, __del__, the exit code), and the program that asked gets the
  status the system reports, a signal too

The protocol: 8 bytes (the length of the rest, the number of arguments) with stdin, stdout and stderr, then the folder,
the arguments and the environment, each ended by a 0 byte. The answer is 4 bytes: the exit code, or minus the signal.
When the asker goes away before that, its script is killed.
"""
import ast
import gc
import os
import select
import signal
import socket
import struct
import sys

CODES = {}
# also loaded: what the tests' fakes and most commands use. None has a submodule somebody could forget to import
PLAIN = ("argparse", "fcntl", "hashlib", "platform", "shutil", "subprocess", "tempfile", "uuid")


def receive(conn):
    """(folder, arguments, environment, the three fds), or None when the asker went away meanwhile"""
    head, fds, _, _ = socket.recv_fds(conn, 8, 3)
    try:
        if len(head) == 8 and len(fds) == 3:
            length, count = struct.unpack("=II", head)
            body = bytearray()
            while len(body) < length and (part := conn.recv(length - len(body))):
                body += part
            if len(body) == length:
                words = bytes(body).split(b"\0")[:-1]
                env = dict(w.split(b"=", 1) for w in words[1 + count:] if b"=" in w)
                asked = os.fsdecode(words[0]), [os.fsdecode(w) for w in words[1:1 + count]], env, fds
                fds = ()
                return asked
        return None
    finally:
        for fd in fds:  # else a reader of the asker's output would wait for its end for ever
            os.close(fd)


def compiled(path):
    """The script's code, compiled once for each text, or None: then the script's own process compiles it, and says there
    what is wrong with it."""
    import warnings
    try:
        with open(path, "rb") as f:
            source = f.read()
        if source not in CODES:
            with warnings.catch_warnings(record=True) as said:
                warnings.simplefilter("always")
                code = compile(source, path, "exec", dont_inherit=True)
            CODES[source] = None if said else code
        return CODES[source]
    except (OSError, SyntaxError, ValueError):
        return None


def serve(path):
    """Fork for each script. Returns in the fork, with what to run."""
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(path)
    listener.listen(512)
    listener.setblocking(False)
    ended, wake = os.pipe()  # a byte for each SIGCHLD
    os.set_blocking(ended, False)
    os.set_blocking(wake, False)
    signal.signal(signal.SIGCHLD, lambda *_: None)
    signal.set_wakeup_fd(wake, warn_on_full_buffer=False)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    parent, going = os.getppid(), {}  # the connection of each script: its pid
    while os.getppid() == parent:
        ready = select.select([listener, ended, *going], [], [], 1)[0]
        if ended in ready:
            os.read(ended, 4096)
        for conn, pid in list(going.items()):
            done, status = os.waitpid(pid, os.WNOHANG)
            if not done and conn in ready:  # the asker never says more: this is its end
                os.kill(pid, signal.SIGKILL)
                done, status = os.waitpid(pid, 0)
            if done:
                try:
                    conn.sendall(struct.pack("=i", os.waitstatus_to_exitcode(status)))
                except OSError:
                    pass
                conn.close()
                del going[conn]
        if listener not in ready:
            continue
        try:
            conn = listener.accept()[0]
        except OSError:  # gone again
            continue
        conn.setblocking(True)
        try:
            asked = receive(conn)
        except OSError:
            asked = None
        if not asked:
            conn.close()
            continue
        cwd, argv, env, fds = asked
        code = compiled(os.path.join(cwd, argv[0]))
        pid = os.fork()
        if not pid:
            signal.set_wakeup_fd(-1)
            signal.signal(signal.SIGCHLD, signal.SIG_DFL)
            signal.signal(signal.SIGINT, signal.default_int_handler)
            for fd in (ended, wake):
                os.close(fd)
            for s in (listener, conn, *going):
                s.close()
            return code, cwd, argv, env, fds
        for fd in fds:
            os.close(fd)
        going[conn] = pid
    os._exit(0)


def become(cwd, argv, env, fds):
    """This process, as `python3 argv...` starts. Returns its __main__."""
    for want, fd in enumerate(fds):
        os.dup2(fd, want)
    for fd in fds:
        os.close(fd)
    os.chdir(cwd)
    os.environb.clear()
    os.environb.update(env)
    import time
    time.tzset()
    sys.stdout.reconfigure(line_buffering=os.isatty(1))  # Python's own stdout: its encoding, name and end
    sys.argv = argv
    sys.path[0] = os.path.dirname(os.path.realpath(argv[0]))
    main = type(sys)("__main__")
    main.__file__, main.__builtins__ = argv[0], __builtins__
    sys.modules["__main__"] = main
    return main


def run(code, main):
    """Run it to its end. Python's own end of a program follows when this returns or raises."""
    try:
        if code is None:
            with open(main.__file__, "rb") as f:
                code = compile(f.read(), main.__file__, "exec", dont_inherit=True)
        exec(code, main.__dict__)
    except SystemExit:
        raise
    except BaseException as e:
        tell(e, getattr(code, "co_filename", main.__file__), main.__file__)
        if isinstance(e, KeyboardInterrupt):  # as Python: ended by the signal, after its own end
            import atexit
            atexit._run_exitfuncs()
            sys.stdout.flush()
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            os.kill(os.getpid(), signal.SIGINT)
        sys.exit(1)


def tell(e, compiled_as, path):
    """The traceback, from the script's first line on, and under this script's path: the code may have been compiled for
    the same script of an earlier test."""
    import linecache
    import traceback
    tb = e.__traceback__
    while tb and tb.tb_frame.f_code.co_filename == __file__:
        tb = tb.tb_next
    if sys.excepthook is not sys.__excepthook__:
        sys.excepthook(type(e), e, tb)
        return
    try:
        with open(path, encoding="utf-8") as f:
            linecache.cache[compiled_as] = (0, None, f.read().splitlines(True), compiled_as)
    except (OSError, ValueError):
        pass
    sys.stderr.write("".join(traceback.format_exception(type(e), e, tb)).replace(compiled_as, path))


def preload(file):
    """The modules that file imports at its top, as it names them."""
    try:
        with open(file, "rb") as f:
            tree = ast.parse(f.read())
    except (OSError, SyntaxError, ValueError):  # the tests will say so, each in its own words
        return
    for node in tree.body:
        names = [a.name for a in node.names] if isinstance(node, ast.Import) else (
            [node.module] if isinstance(node, ast.ImportFrom) and node.module and not node.level else [])
        for name in names:
            try:
                __import__(name)
            except ImportError:  # the script that needs it will say so
                pass


if __name__ == "__main__":
    preload(sys.argv[2])
    for plain in PLAIN:
        __import__(plain)
    gc.collect()
    gc.freeze()  # the forks share these pages, and do not look through them again at their end
    CODE, *WHAT = serve(sys.argv[1])
    run(CODE, become(*WHAT))

#!/usr/bin/env python3
"""The guard's hooks run this (item 47). It loads guard.py by its exact path, so Python reads the bytecode the
installer compiled into the snapshot instead of compiling guard.py on every call (about 15 ms of each call). The
bytecode is checked-hash: Python hashes guard.py on each load and compiles it afresh when the hash differs, so stale
bytecode never runs; with no bytecode it compiles guard.py in memory, as before. sys.path is left as `python3 -I`
sets it (no script folder): nothing beside this file can stand in for a module the guard imports (D-03).
`install.sh --status` compiles guard.py again and checks the snapshot's bytecode byte for byte (D-01, D-04). If the
guard cannot load, the launcher exits 2: Claude Code then blocks the tool call (fail closed), the reason on stderr."""
import importlib.util
import os
import sys

sys.dont_write_bytecode = True  # never write a cache: the snapshot's bytecode comes from the installer only
try:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "guard.py")
    spec = importlib.util.spec_from_file_location("guard", path)
    guard = importlib.util.module_from_spec(spec)
    sys.modules["guard"] = guard
    spec.loader.exec_module(guard)
    main = guard.cli_main
except BaseException as e:  # noqa: BLE001 - a guard that cannot load blocks, whatever the reason
    sys.stderr.write("devproc: the guard could not load (%s: %s); blocked. Reinstall or upgrade devproc.\n"
                     % (type(e).__name__, e))
    sys.exit(2)
main(sys.argv[1:])

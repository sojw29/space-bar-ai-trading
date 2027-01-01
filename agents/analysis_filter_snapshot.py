"""Save, verify or recover a registered V26 research version in a new private directory.

The trusted installation supplies the registration pins. Snapshot code is never
imported or executed. The directory contains only plan.json, protocol.json and
the pinned agents/*.py sources. It grants no trading or promotion authority.
Use POSIX paths without links or '..', and a new destination outside the
installed tree and backup. Prices and reports must be kept separately.
"""
import argparse
from contextlib import contextmanager, ExitStack
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from agents.analysis_filter_registration import _PINS


_TREE = Path(__file__).resolve().parents[1]
_REGISTRATIONS = Path("docs/paper_room_trials/filters")
_FLAGS = dict(paper_only=True, orders_enabled=False, live_trading_approved=False,
              strategy_approved=False, independent_oos_verified=False, validated_edge=False)


def _require(ok):
    if not ok:
        raise ValueError("INVALID_FILTER_SNAPSHOT")


@contextmanager
def _directory(path):
    """Walk existing directories without following links, including ancestors."""
    if os.name != "posix":
        raise OSError("PRIVATE_DIRECTORY_UNSUPPORTED")
    path = path.absolute()
    _require(path.anchor == "/" and ".." not in path.parts)
    with ExitStack() as stack:
        parent = None
        for part in path.parts:
            parent = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            stack.callback(os.close, parent)
        yield parent


def _read(folder, name, digest, limit):
    _require(stat.S_ISREG(os.stat(name, dir_fd=folder, follow_symlinks=False).st_mode))
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        _require(stat.S_ISREG(info.st_mode) and info.st_size <= limit)
        raw = stream.read(limit+1)
    _require(len(raw) <= limit and sha256(raw).hexdigest() == digest)
    return raw


def _collect(name, root, *, installed=False):
    # Check the independently published digest before parsing any manifest.
    # The installed scorer can have drifted or be missing during recovery.
    _require(type(name) is str and name in _PINS)
    folder = root / _REGISTRATIONS / name if installed else root
    with _directory(folder) as docs:
        if not installed:
            _require(set(os.listdir(docs)) == {"plan.json", "protocol.json", "agents"})
        protocol = _read(docs, "protocol.json", _PINS[name], 32768)
        spec = json.loads(protocol)
        plan = _read(docs, "plan.json", spec["plan_sha256"], 32768)
        parent = json.loads(plan)
    for record in (parent, spec):
        _require(all(record[k] is v for k, v in _FLAGS.items()))
    _require(spec["used_for_book"] is False and spec["weights_changed"] is False)
    modules = parent["source_sha256"] | spec["additional_source_sha256"]
    _require(len(modules) == 31 and all(re.fullmatch("[a-z][a-z0-9_]*", k) for k in modules))
    files = {}
    with _directory(root / "agents") as agents:
        if not installed:
            _require(set(os.listdir(agents)) == {k+".py" for k in modules})
        for module, digest in sorted(modules.items()):
            files["agents/"+module+".py"] = _read(agents, module+".py", digest, 1024*1024)
    files.update({"plan.json": plan, "protocol.json": protocol})
    # The historical and forward samples can pin the same code version.
    version = sha256(json.dumps(modules, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    summary = dict(name=name, version_sha256=version, source_count=len(modules),
                   plan_sha256=spec["plan_sha256"], protocol_sha256=_PINS[name],
                   used_for_book=False, weights_changed=False, **_FLAGS)
    return files, summary


@contextmanager
def _reserve(parent, name):
    """Reserve a fresh directory exclusively. Never remove a preexisting tree."""
    os.mkdir(name, 0o700, dir_fd=parent)
    try:
        fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            _require(os.fstat(fd).st_mode & 0o077 == 0 and not os.listdir(fd))
            yield fd
        finally:
            os.close(fd)
    except BaseException:
        os.rmdir(name, dir_fd=parent)
        raise


def _write(folder, name, raw, cleanup):
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=folder)
    with os.fdopen(fd, "wb") as stream:
        cleanup.callback(os.unlink, name, dir_fd=folder)
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _save(name, root, destination, *, installed=False):
    dest = Path(destination).absolute()
    _require(dest.name and ".." not in dest.parts and not dest.is_relative_to(_TREE)
             and not dest.is_relative_to(root.absolute()))
    files, expected = _collect(name, root, installed=installed)
    with _directory(dest.parent) as parent, _reserve(parent, dest.name) as output:
        # Roll back only the files created exclusively by this invocation.
        # Write the protocol last so an interrupted copy cannot verify.
        with _reserve(output, "agents") as modules, ExitStack() as cleanup:
            for path, raw in files.items():
                folder = modules if path.startswith("agents/") else output
                _write(folder, Path(path).name, raw, cleanup)
            _require(verify(name, dest) == expected)
            cleanup.pop_all()
    return expected


def freeze(name, destination):
    """Snapshot the active source files after checking the chosen registration."""
    return _save(name, _TREE, destination, installed=True)


def verify(name, snapshot_dir):
    """Read and verify a complete sealed source set without executing it."""
    return _collect(name, Path(snapshot_dir))[1]


def restore(name, snapshot_dir, destination):
    """Recover an authenticated copy alongside the installed version."""
    return _save(name, Path(snapshot_dir), destination)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for action in (freeze, verify, restore):
        cmd = commands.add_parser(action.__name__)
        cmd.set_defaults(action=action)
        cmd.add_argument("name", choices=sorted(_PINS))
        if action is not freeze:
            cmd.add_argument("snapshot_dir", type=Path)
        if action is not verify:
            cmd.add_argument("destination", type=Path)
    args = vars(parser.parse_args())
    args.pop("command")
    action = args.pop("action")
    try:
        print(json.dumps(action(**args), sort_keys=True))
    except (ValueError, OSError):
        parser.error("FILTER_SNAPSHOT_UNAVAILABLE")


if __name__ == "__main__":
    main()

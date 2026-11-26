#!/usr/bin/env python3
"""Stage Linux configuration files with a separate, Git-friendly permission manifest.

add takes regular files and leaf symlinks; every ancestor below --root is recorded.
restore accepts files or subtree names and reapplies their shared directory metadata.
drop removes tracked copies only. The containing checkout should be private if
the inputs are confidential, since staged files use 0644 and directories use 0755.
Only content, link targets, mode, numeric UID and GID are represented.
Under sudo, staged copies belong to SUDO_UID:SUDO_GID. Use recover with the same
credentials after interrupting an update. Restore replaces each file atomically.
"""
import argparse
from contextlib import contextmanager
import errno
import fcntl
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import sys
import tempfile
from typing import NamedTuple


class Error(ValueError):
    pass


class Entry(NamedTuple):
    kind: str
    mode: int
    uid: int
    gid: int


HEADER = "# cfgstage-v1\ttype\tmode\tuid\tgid\tpath (JSON string)\n"
DIR = os.O_DIRECTORY | os.O_NOFOLLOW
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def pathname(s):
    parts = s.split("/")
    if ".." in parts or "\0" in s:
        raise Error(f"invalid path: {s!r}")
    parts = [part for part in parts if part not in ("", ".")]
    if not parts:
        raise Error("specify a file or a subtree; use --all for the whole selection")
    return "/" + "/".join(parts)


def ancestors(paths):
    result = set()
    for path in paths:
        directory = os.path.dirname(path)
        while directory != "/" and directory not in result:
            result.add(directory)
            directory = os.path.dirname(directory)
    return result


def ordered(paths):
    return sorted(paths, key=os.fsencode)


def row(path, entry):
    return (f"{entry.kind}\t{entry.mode:04o}\t{entry.uid}\t{entry.gid}\t"
            f"{json.dumps(path, ensure_ascii=True)}\n")


@contextmanager
def at_dir(root, path="/", readable=False):
    """Open each component relative to its parent, without following symlinks."""
    # O_PATH allows traversal of searchable directories without directory listing rights.
    fd = os.open(root, DIR | os.O_PATH)
    try:
        for name in filter(None, path.split("/")):
            child = os.open(name, DIR | os.O_PATH, dir_fd=fd)
            os.close(fd)
            fd = child
        if readable:
            child = os.open(".", DIR | os.O_RDONLY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def attrs(kind, st):
    return Entry(kind, stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid)


def owner_mode(fd, entry):
    # The procfs link refers to the pinned inode; fchmod/fchown reject O_PATH fds.
    ref = f"/proc/self/fd/{fd}" if entry.kind == "d" else fd
    st = os.fstat(fd)
    if (st.st_uid, st.st_gid) != (entry.uid, entry.gid):
        os.chown(ref, entry.uid, entry.gid)
        st = os.fstat(fd)  # chown can clear setuid/setgid
    if stat.S_IMODE(st.st_mode) != entry.mode:
        os.chmod(ref, entry.mode)
        st = os.fstat(fd)
    if attrs(entry.kind, st) != entry:
        raise Error(f"filesystem did not apply requested attributes: {entry}")


def file_kind(st, name):
    if stat.S_ISREG(st.st_mode):
        return "f"
    if stat.S_ISLNK(st.st_mode):
        return "l"
    raise Error(f"{name!r}: expected a regular file or a symbolic link")


@contextmanager
def source(root, path, expected=None):
    parent, name = os.path.split(path)
    with at_dir(root, parent) as fd:
        st = os.stat(name, dir_fd=fd, follow_symlinks=False)
        kind = file_kind(st, path)
        if expected and kind != expected:
            raise Error(f"{path!r}: expected {expected}, found {kind}")
        if kind == "l":
            if stat.S_IMODE(st.st_mode) != 0o777:
                raise Error(f"{path!r}: cannot reproduce nonstandard symlink permissions on Linux")
            with io.BytesIO(os.fsencode(os.readlink(name, dir_fd=fd))) as stream:
                yield attrs(kind, st), stream
        else:
            with os.fdopen(os.open(name, READ, dir_fd=fd), "rb") as stream:
                st = os.fstat(stream.fileno())
                if file_kind(st, path) != "f":
                    raise Error(f"{path!r}: file type changed during read")
                yield attrs(kind, st), stream


def leaf_exists(fd, name):
    try:
        st = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    file_kind(st, name)  # refuse to replace devices, sockets, FIFOs or directories
    return True


def install(fd, name, entry, stream):
    """Create beside the destination, set metadata, then publish by rename."""
    leaf_exists(fd, name)
    temp = ".cfgstage-" + secrets.token_hex(12)
    if entry.kind == "l":
        os.symlink(stream.read(), temp, dir_fd=fd)
    else:
        out = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
    try:
        if entry.kind == "l":
            st = os.stat(temp, dir_fd=fd, follow_symlinks=False)
            if (st.st_uid, st.st_gid) != (entry.uid, entry.gid):
                os.chown(temp, entry.uid, entry.gid, dir_fd=fd, follow_symlinks=False)
        else:
            with os.fdopen(out, "wb") as dest:
                shutil.copyfileobj(stream, dest)
                dest.flush()
                owner_mode(dest.fileno(), entry)
        os.replace(temp, name, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        try:
            os.unlink(temp, dir_fd=fd)
        except FileNotFoundError:
            pass


def make_dir(root, path):
    parent, name = os.path.split(path)
    with at_dir(root, parent) as fd:
        try:
            os.mkdir(name, 0o700, dir_fd=fd)
        except FileExistsError:
            pass
    with at_dir(root, path):
        pass  # also check that an existing path is a real directory


def read_manifest(path):
    with os.fdopen(os.open(path, READ), "r", encoding="ascii") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode) or stream.readline() != HEADER:
            raise Error(f"invalid manifest: {path}")
        entries = {}
        for line_no, line in enumerate(stream, 2):
            try:
                kind, mode, uid, gid, quoted = line.rstrip("\n").split("\t")
                key = json.loads(quoted)
                entry = Entry(kind, int(mode, 8), int(uid), int(gid))
                if (kind not in ("d", "f", "l") or not isinstance(key, str)
                        or pathname(key) != key or key in entries
                        or not 0 <= entry.mode <= 0o7777
                        or not 0 <= entry.uid < 2**32-1 or not 0 <= entry.gid < 2**32-1
                        or (kind == "l" and entry.mode != 0o777)):
                    raise ValueError
                os.fsencode(key)
            except (TypeError, ValueError) as exc:
                raise Error(f"{path}:{line_no}: invalid entry") from exc
            entries[key] = entry
    leaves = [key for key, entry in entries.items() if entry.kind != "d"]
    if ancestors(leaves) != {key for key, entry in entries.items() if entry.kind == "d"}:
        raise Error(f"{path}: inconsistent directory entries")
    return entries


def input_paths(args):
    paths = list(args.paths)
    if args.files_from is not None:
        data = (sys.stdin.buffer.read() if args.files_from == "-"
                else Path(args.files_from).read_bytes())
        paths.extend(os.fsdecode(s) for s in data.split(b"\0" if args.null else b"\n") if s)
    elif args.null:
        raise Error("--null requires --files-from")
    return ordered({pathname(s) for s in paths})


def select(entries, paths, all_entries):
    leaves = {p for p, e in entries.items() if e.kind != "d"}
    if all_entries:
        if paths:
            raise Error("--all and explicit paths are mutually exclusive")
        return ordered(leaves)
    if not paths:
        raise Error("specify paths, --files-from, or --all")
    for path in paths:
        if path not in entries:
            raise Error(f"untracked path: {path!r}")
    chosen = set(paths)
    return ordered(p for p in leaves if p in chosen or ancestors([p]) & chosen)


def invoking_owner():
    if os.geteuid() == 0 and "SUDO_UID" in os.environ and "SUDO_GID" in os.environ:
        return int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"])
    return os.geteuid(), os.getegid()


class Store:
    def __init__(self, stage):
        p = Path(stage)
        if not p.name or p.name == "..":
            raise Error("--stage must name a directory beneath an existing parent")
        self.stage = p.parent.resolve(strict=True) / p.name
        self.meta = self.stage.with_name(p.name + ".tsv")
        self.pending = self.stage.with_name("." + p.name + ".cfgstage-pending")

    def check_root(self, root, paths):
        for base in (self.stage, self.meta, self.pending):
            if root == base or base in root.parents:
                raise Error(f"system root overlaps the store: {root}")
        for path in paths:
            item = root / path.lstrip("/")
            if any(item == base or base in item.parents
                   for base in (self.stage, self.meta, self.pending)):
                raise Error(f"path overlaps the store: {path!r}")

    def prepare(self, command, root, entries, leaves, work):
        changed = dict(entries)
        dirs = ancestors(leaves)
        if command == "add":
            for path in ordered(dirs):
                with at_dir(root, path) as fd:
                    changed[path] = attrs("d", os.fstat(fd))
            for i, path in enumerate(leaves):
                with source(root, path) as (entry, stream), (work / str(i)).open("xb") as dest:
                    changed[path] = entry
                    shutil.copyfileobj(stream, dest)
                if path not in entries:
                    parent, name = os.path.split(path)
                    try:
                        with at_dir(self.stage, parent) as fd:
                            exists = leaf_exists(fd, name)
                    except FileNotFoundError:
                        exists = False
                    if exists:
                        raise Error(f"untracked staging file already exists: {path!r}")
            for path in dirs | set(leaves):
                if path in entries and (changed[path].kind == "d") != (entries[path].kind == "d"):
                    raise Error(f"file/directory conflict; drop the old selection first: {path!r}")
        else:
            for path in leaves:
                del changed[path]
            dirs -= ancestors(p for p, e in changed.items() if e.kind != "d")
            for path in dirs:
                del changed[path]
        with (work / "manifest").open("x", encoding="ascii") as stream:
            stream.write(HEADER)
            stream.writelines(row(p, changed[p]) for p in ordered(changed))
        plan = [command, leaves, ordered(dirs), invoking_owner()]
        (work / "operations").write_text(json.dumps(plan), encoding="ascii")

    def apply(self):
        work = self.pending
        command, leaves, dirs, owner = json.loads((work / "operations").read_text("ascii"))
        if command not in ("add", "drop") or any(pathname(p) != p for p in leaves + dirs):
            raise Error("invalid pending operation")
        entries = read_manifest(work / "manifest")
        folder = Entry("d", 0o755, *owner)
        regular = Entry("f", 0o644, *owner)
        if command == "add":
            self.stage.mkdir(mode=0o700, exist_ok=True)
            with at_dir(self.stage) as fd:
                owner_mode(fd, folder)
            for path in dirs:
                make_dir(self.stage, path)
                with at_dir(self.stage, path) as fd:
                    owner_mode(fd, folder)
            for i, path in enumerate(leaves):
                parent, name = os.path.split(path)
                entry = regular._replace(kind=entries[path].kind)
                with at_dir(self.stage, parent) as fd, (work / str(i)).open("rb") as data:
                    install(fd, name, entry, data)
        else:
            deleting_dirs = set(dirs)
            for path in leaves + list(reversed(dirs)):
                parent, name = os.path.split(path)
                try:
                    with at_dir(self.stage, parent) as fd:
                        if path in entries:
                            raise Error(f"pending deletion still tracked: {path!r}")
                        if path in deleting_dirs:
                            os.rmdir(name, dir_fd=fd)
                        elif leaf_exists(fd, name):
                            os.unlink(name, dir_fd=fd)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    if path not in deleting_dirs or exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                        raise
        with at_dir(self.stage.parent) as fd, (work / "manifest").open("rb") as data:
            install(fd, self.meta.name, regular, data)

    def finish(self, trash):
        self.apply()
        os.rename(self.pending, trash)  # retire the complete journal before cleanup
        shutil.rmtree(trash)

    def update(self, command, root, entries, leaves):
        with tempfile.TemporaryDirectory(prefix=".cfgstage-", dir=self.stage.parent) as tmp:
            work = Path(tmp) / "work"
            work.mkdir(mode=0o700)
            self.prepare(command, root, entries, leaves, work)
            os.rename(work, self.pending)
            self.finish(work)


def restore(store, root, entries, leaves, dry):
    dirs = ordered(ancestors(leaves))
    for path in dirs + leaves:
        if entries[path].kind != "d":
            with source(store.stage, path, entries[path].kind):
                pass
        parent, name = os.path.split(path)
        try:
            if entries[path].kind == "d":
                with at_dir(root, path):
                    pass
            else:
                with at_dir(root, parent) as fd:
                    leaf_exists(fd, name)
        except FileNotFoundError:
            pass
    if dry:
        for path in ordered(set(dirs) | set(leaves)):
            sys.stdout.write(row(path, entries[path]))
        return
    for path in dirs:
        make_dir(root, path)
    for path in leaves:
        parent, name = os.path.split(path)
        entry = entries[path]
        with source(store.stage, path, entry.kind) as (_, data), at_dir(root, parent) as fd:
            install(fd, name, entry, data)
    for path in reversed(dirs):
        with at_dir(root, path) as fd:
            owner_mode(fd, entries[path])


def main():
    os.umask(0o077)  # private working files, public modes set explicitly
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--stage", default="./rootfs", help="staging tree (manifest: DIR.tsv)")
    parser.add_argument("--root", default="/", help="existing system root for add/restore")
    subs = parser.add_subparsers(dest="command", required=True)
    for cmd, help_text in (("add", "capture or refresh selected files and links"),
                           ("restore", "install staged contents and original attributes"),
                           ("drop", "remove staged copies and prune unused directory records"),
                           ("list", "print the sorted permission manifest"),
                           ("recover", "finish an interrupted add or drop")):
        sub = subs.add_parser(cmd, help=help_text, allow_abbrev=False)
        if cmd in ("list", "recover"):
            continue
        sub.add_argument("-T", "--files-from", metavar="FILE", help="one path per line; '-' reads stdin")
        sub.add_argument("-0", "--null", action="store_true", help="NUL-delimited input with -T")
        sub.add_argument("paths", nargs="*", help="paths relative to system root, with optional leading /")
        if cmd != "add":
            sub.add_argument("--all", action="store_true", help="select all tracked files")
            sub.add_argument("-n", "--dry-run", action="store_true", help="show affected records")
    args = parser.parse_args()
    store = Store(args.stage)
    with at_dir(store.stage.parent, readable=True) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.command == "recover":
            if os.path.lexists(store.pending):
                with tempfile.TemporaryDirectory(prefix=".cfgstage-", dir=store.stage.parent) as tmp:
                    store.finish(Path(tmp) / "done")
            return
        if os.path.lexists(store.pending):
            raise Error("unfinished update; fix the reported cause and run 'recover' with the same --stage")
        try:
            entries = read_manifest(store.meta)
        except FileNotFoundError:
            if args.command != "add":
                raise
            if os.path.lexists(store.stage):
                with at_dir(store.stage, readable=True) as fd:
                    if os.listdir(fd):
                        raise Error(f"no manifest for nonempty staging directory: {store.stage}")
            entries = {}
        if args.command == "list":
            sys.stdout.write(HEADER)
            for path in ordered(entries):
                sys.stdout.write(row(path, entries[path]))
            return
        paths = input_paths(args)
        if args.command == "add":
            if not paths:
                raise Error("add requires at least one file")
            selected = paths
        else:
            selected = select(entries, paths, args.all)
        root = Path(args.root).resolve(strict=True) if args.command != "drop" else None
        if root is not None:
            store.check_root(root, selected)
        if args.command == "restore":
            restore(store, root, entries, selected, args.dry_run)
        elif args.command == "drop" and args.dry_run:
            remaining = {p for p, e in entries.items() if e.kind != "d"} - set(selected)
            for path in ordered(set(selected) | (ancestors(selected) - ancestors(remaining))):
                sys.stdout.write(row(path, entries[path]))
        elif selected:
            store.update(args.command, root, entries, selected)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"cfgstage: {error}")

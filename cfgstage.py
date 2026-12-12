#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# MIT License
#
# Copyright (c) 2026 RedSky
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""Stage Linux configuration files with a separate, Git-friendly permission manifest.

Use absolute configuration paths such as /etc/hosts within the selected system root.
add takes regular files and leaf symlinks; every ancestor below --root is recorded.
restore accepts files or subtree names and reapplies their shared directory metadata.
drop removes tracked copies only. The containing checkout should be private if
the inputs are confidential, since staged files use 0644 and directories use 0755.
verify checks staged bytes; rehash accepts edits without recapturing system files.
Under sudo, staged copies belong to SUDO_UID:SUDO_GID. Use recover with the same
credentials after interrupting an update. Restore replaces each file atomically.
"""
import argparse
from contextlib import contextmanager
import errno
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import sys
import tempfile
from typing import NamedTuple


class Error(ValueError):
    pass


class ChecksumMismatch(Error):
    pass


class RelativePathError(Error):
    pass


class Entry(NamedTuple):
    kind: str
    mode: int
    uid: int
    gid: int
    checksum: str = "-"


HEADER_V1 = "# cfgstage-v1\ttype\tmode\tuid\tgid\tpath (JSON string)\n"
HEADER = "# cfgstage-v2\ttype\tmode\tuid\tgid\tchecksum\tpath (JSON string)\n"
ALGORITHMS = {"sha256": 64, "sha512": 128}
DEFAULT_ALGORITHM = "sha256"
DIR = os.O_DIRECTORY | os.O_NOFOLLOW
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def pathname(s):
    # The leading slash denotes the system root, even when --root is elsewhere.
    if not s.startswith("/"):
        raise RelativePathError(f"configuration path must start with '/': {s!r}")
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


def row(path, entry, header=HEADER):
    checksum = "" if header == HEADER_V1 else entry.checksum + "\t"
    return (f"{entry.kind}\t{entry.mode:04o}\t{entry.uid}\t{entry.gid}\t"
            f"{checksum}{json.dumps(path, ensure_ascii=True)}\n")


def write_manifest(stream, entries, header=HEADER):
    stream.write(header)
    stream.writelines(row(p, entries[p], header) for p in ordered(entries))


def transfer(stream, algorithm, dest=None):
    """Hash exactly the bytes copied, or just copy them when hashing is disabled."""
    if algorithm == "none":
        if dest is not None:
            shutil.copyfileobj(stream, dest)
        return "-"
    hasher = hashlib.new(algorithm)
    while True:
        chunk = stream.read(128 * 1024)
        if not chunk:
            break
        hasher.update(chunk)
        if dest is not None:
            dest.write(chunk)
    return f"{algorithm}:{hasher.hexdigest()}"


def checked_transfer(stream, expected, path, dest=None):
    algorithm = recorded_algorithm(expected) or "none"
    actual = transfer(stream, algorithm, dest)
    if actual != expected:
        raise ChecksumMismatch(f"{path!r}: expected {expected}, got {actual}")


def recorded_algorithm(checksum):
    if checksum != "-":
        return checksum.partition(":")[0]
    return None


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
            # Reopen the pinned directory for operations such as listdir and flock.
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
    if attrs(entry.kind, st) != entry._replace(checksum="-"):
        raise Error(f"filesystem did not apply requested attributes: {entry}")


def file_kind(st, name):
    if stat.S_ISREG(st.st_mode):
        return "f"
    if stat.S_ISLNK(st.st_mode):
        return "l"
    raise Error(f"{name!r}: expected a regular file or a symbolic link")


@contextmanager
def source(root, path, expected=None, symlinks="preserve"):
    parent, name = os.path.split(path)
    with at_dir(root, parent) as fd:
        st = os.stat(name, dir_fd=fd, follow_symlinks=False)
        kind = file_kind(st, path)
        if expected and kind != expected:
            raise Error(f"{path!r}: expected {expected}, found {kind}")
        if kind == "l":
            if symlinks == "error":
                raise Error(f"{path!r}: symbolic link rejected by --symlinks=error")
            if symlinks == "skip":
                print(f"cfgstage: skipping symbolic link {path!r}", file=sys.stderr)
                yield attrs(kind, st), None
                return
            if stat.S_IMODE(st.st_mode) != 0o777:
                raise Error(f"{path!r}: cannot reproduce nonstandard symlink permissions on Linux")
            # Hash and archive the link text itself, even for dangling links.
            with io.BytesIO(os.fsencode(os.readlink(name, dir_fd=fd))) as stream:
                yield attrs(kind, st), stream
        else:
            with os.fdopen(os.open(name, READ, dir_fd=fd), "rb") as stream:
                # The path may now refer to a different file. Take attributes
                # from the same open file that supplies the bytes.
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


def install(fd, name, entry, stream, *, path=None):
    """Create beside the destination, set metadata, then publish by rename."""
    leaf_exists(fd, name)
    temp = ".cfgstage-" + secrets.token_hex(12)
    if entry.kind == "l":
        target = stream.read()
        checked_transfer(io.BytesIO(target), entry.checksum, path or name)
        os.symlink(target, temp, dir_fd=fd)
    else:
        out = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
    try:
        if entry.kind == "l":
            st = os.stat(temp, dir_fd=fd, follow_symlinks=False)
            if (st.st_uid, st.st_gid) != (entry.uid, entry.gid):
                os.chown(temp, entry.uid, entry.gid, dir_fd=fd, follow_symlinks=False)
        else:
            with os.fdopen(out, "wb") as dest:
                checked_transfer(stream, entry.checksum, path or name, dest)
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
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise Error(f"invalid manifest: {path}")
        header = stream.readline()
        if header not in (HEADER, HEADER_V1):
            raise Error(f"invalid manifest: {path}")
        entries = {}
        for line_no, line in enumerate(stream, 2):
            try:
                fields = line.rstrip("\n").split("\t")
                if header == HEADER_V1:
                    kind, mode, uid, gid, quoted = fields
                    checksum = "-"
                else:
                    kind, mode, uid, gid, checksum, quoted = fields
                    if checksum != "-":
                        algorithm, sep, digest = checksum.partition(":")
                        if (kind == "d" or not sep or ALGORITHMS.get(algorithm) != len(digest)
                                or not re.fullmatch(r"[0-9a-f]+", digest)):
                            raise ValueError("invalid checksum")
                key = json.loads(quoted)
                entry = Entry(kind, int(mode, 8), int(uid), int(gid), checksum)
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
    # Directory records must cover exactly the parents needed by the leaves.
    leaves = [key for key, entry in entries.items() if entry.kind != "d"]
    if ancestors(leaves) != {key for key, entry in entries.items() if entry.kind == "d"}:
        raise Error(f"{path}: inconsistent directory entries")
    return header, entries


def input_paths(args):
    # Check the input sources before filtering. An empty list must never
    # turn a restricted selection into an operation on the whole archive.
    if getattr(args, "all", False) and (args.paths or args.files_from is not None):
        raise Error("--all cannot be combined with paths or -T")
    paths = {pathname(s) for s in args.paths}
    skipped = False
    if args.files_from is not None:
        data = (sys.stdin.buffer.read() if args.files_from == "-"
                else Path(args.files_from).read_bytes())
        for number, raw in enumerate(data.split(b"\0" if args.null else b"\n"), 1):
            if not raw:
                continue
            try:
                paths.add(pathname(os.fsdecode(raw)))
            except RelativePathError as exc:
                print(f"cfgstage: {args.files_from}:{number}: skipping entry: {exc}", file=sys.stderr)
                skipped = True
    elif args.null:
        raise Error("--null requires --files-from")
    return ordered(paths), skipped


def select(entries, paths, all_entries):
    leaves = {p for p, e in entries.items() if e.kind != "d"}
    if all_entries:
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

    def prepare(self, command, root, entries, leaves, work, checksum, symlinks):
        changed = dict(entries)
        if command == "add":
            captured = []
            for path in leaves:
                with source(root, path, symlinks=symlinks) as (entry, stream):
                    if stream is None:
                        continue
                    # apply() uses each leaf's position as its payload name.
                    # Skipped symlinks must leave no gaps in this sequence.
                    with (work / str(len(captured))).open("xb") as dest:
                        changed[path] = entry._replace(checksum=transfer(stream, checksum, dest))
                captured.append(path)
                if path not in entries:
                    parent, name = os.path.split(path)
                    try:
                        with at_dir(self.stage, parent) as fd:
                            exists = leaf_exists(fd, name)
                    except FileNotFoundError:
                        exists = False
                    if exists:
                        raise Error(f"untracked staging file already exists: {path!r}")
            if not captured:
                return False
            leaves = captured
            dirs = ancestors(leaves)
            for path in ordered(dirs):
                with at_dir(root, path) as fd:
                    changed[path] = attrs("d", os.fstat(fd))
            for path in dirs | set(leaves):
                if path in entries and (changed[path].kind == "d") != (entries[path].kind == "d"):
                    raise Error(f"file/directory conflict; drop the old selection first: {path!r}")
        else:
            dirs = ancestors(leaves)
            for path in leaves:
                del changed[path]
            # Keep shared parents as long as any tracked leaf still needs them.
            dirs -= ancestors(p for p, e in changed.items() if e.kind != "d")
            for path in dirs:
                del changed[path]
        with (work / "manifest").open("x", encoding="ascii") as stream:
            write_manifest(stream, changed)
        plan = [command, leaves, ordered(dirs), invoking_owner()]
        (work / "operations").write_text(json.dumps(plan), encoding="ascii")
        return True

    def apply(self):
        # Recovery replays the whole plan, including steps that already ran.
        # The journal holds the captured bytes so the source can be offline.
        work = self.pending
        command, leaves, dirs, owner = json.loads((work / "operations").read_text("ascii"))
        if command not in ("add", "drop") or any(pathname(p) != p for p in leaves + dirs):
            raise Error("invalid pending operation")
        _, entries = read_manifest(work / "manifest")
        # Original ownership and modes live in the manifest for restore.
        # Staged copies belong to the user who initiated the update.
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
                entry = regular._replace(kind=entries[path].kind, checksum=entries[path].checksum)
                with at_dir(self.stage, parent) as fd, (work / str(i)).open("rb") as data:
                    install(fd, name, entry, data, path=path)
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
                    # A previous attempt may already have removed this subtree.
                    pass
                except OSError as exc:
                    # Untracked children can keep a directory on disk after drop.
                    if path not in deleting_dirs or exc.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                        raise
        with at_dir(self.stage.parent) as fd, (work / "manifest").open("rb") as data:
            install(fd, self.meta.name, regular, data)

    def finish(self, trash):
        self.apply()
        # Even after the manifest is installed, recover may replay this plan.
        # Rename it before cleanup so recover only sees complete journals.
        os.rename(self.pending, trash)
        shutil.rmtree(trash)

    def update(self, command, root, entries, leaves, checksum=DEFAULT_ALGORITHM, symlinks="preserve"):
        with tempfile.TemporaryDirectory(prefix=".cfgstage-", dir=self.stage.parent) as tmp:
            work = Path(tmp) / "work"
            work.mkdir(mode=0o700)
            if not self.prepare(command, root, entries, leaves, work, checksum, symlinks):
                return
            # Publish the plan outside the temporary directory so it survives
            # cleanup if applying the update fails.
            os.rename(work, self.pending)
            self.finish(work)

    def rehash(self, entries, leaves, algorithm):
        for path in leaves:
            entry = entries[path]
            selected = algorithm or recorded_algorithm(entry.checksum) or DEFAULT_ALGORITHM
            with source(self.stage, path, entry.kind) as (_, data):
                entries[path] = entry._replace(checksum=transfer(data, selected))
        # Read every selected item before publishing the updated manifest in one rename.
        with tempfile.TemporaryFile("w+", encoding="ascii", dir=self.stage.parent) as stream:
            write_manifest(stream, entries)
            stream.seek(0)
            regular = Entry("f", 0o644, *invoking_owner())
            with at_dir(self.stage.parent) as fd:
                install(fd, self.meta.name, regular, stream.buffer)


def verify(store, entries, leaves):
    failed = False
    for path in leaves:
        entry = entries[path]
        status = "OK" if entry.checksum != "-" else "UNRECORDED"
        try:
            with source(store.stage, path, entry.kind) as (_, data):
                checked_transfer(data, entry.checksum, path)
        except ChecksumMismatch as exc:
            status = "MISMATCH"
            print(f"cfgstage: {exc}", file=sys.stderr)
        except (OSError, Error) as exc:
            status = "ERROR"
            print(f"cfgstage: {path!r}: {exc}", file=sys.stderr)
        print(f"{status}\t{json.dumps(path)}")
        if status != "OK":
            failed = True
    return int(failed)


def restore(store, root, entries, leaves, dry, verify_checksums):
    dirs = ordered(ancestors(leaves))
    # Preflight the entire selection before writing. With verification enabled,
    # install() rechecks recorded digests in case a staged file changed.
    for path in dirs + leaves:
        if entries[path].kind != "d":
            with source(store.stage, path, entries[path].kind) as (_, data):
                if verify_checksums:
                    checked_transfer(data, entries[path].checksum, path)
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
        if not verify_checksums:
            entry = entry._replace(checksum="-")
        with source(store.stage, path, entry.kind) as (_, data), at_dir(root, parent) as fd:
            install(fd, name, entry, data, path=path)
    # A restrictive parent mode could prevent access to unfinished children.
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
                           ("verify", "check selected staged files and link targets"),
                           ("rehash", "accept staged edits by updating only their checksums"),
                           ("drop", "remove staged copies and prune unused directory records"),
                           ("list", "print the sorted permission manifest"),
                           ("recover", "finish an interrupted add or drop")):
        sub = subs.add_parser(cmd, help=help_text, allow_abbrev=False)
        if cmd in ("list", "recover"):
            continue
        sub.add_argument("-T", "--files-from", metavar="FILE",
                         help="one path per line ('-' for stdin). Skip relative paths and exit 1 if any were skipped")
        sub.add_argument("-0", "--null", action="store_true", help="NUL-delimited input with -T")
        sub.add_argument("paths", nargs="*", help="absolute paths within the system root (e.g. /etc/hosts)")
        if cmd != "add":
            sub.add_argument("--all", action="store_true", help="select all tracked files")
        if cmd in ("restore", "drop"):
            sub.add_argument("-n", "--dry-run", action="store_true", help="show affected records")
        if cmd in ("add", "rehash"):
            default = DEFAULT_ALGORITHM if cmd == "add" else None
            detail = ("default: sha256" if cmd == "add" else
                      "default: recorded algorithm, or sha256 for unrecorded entries")
            sub.add_argument("--checksum", choices=[*ALGORITHMS, "none"], default=default,
                             help=f"algorithm for selected files and links ({detail})")
        if cmd == "add":
            sub.add_argument("--symlinks", choices=("preserve", "skip", "error"), default="preserve",
                             help="how to capture a final symbolic link (default: preserve)")
        if cmd == "restore":
            sub.add_argument("--no-verify", action="store_true",
                             help="skip content checksums, retaining path and type checks")
    args = parser.parse_args()
    store = Store(args.stage)
    # The parent exists before the first add and stays in place when the
    # manifest is replaced. Readers take the same lock before checking pending.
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
            header, entries = read_manifest(store.meta)
        except FileNotFoundError:
            if args.command != "add":
                raise
            if os.path.lexists(store.stage):
                with at_dir(store.stage, readable=True) as fd:
                    if os.listdir(fd):
                        raise Error(f"no manifest for nonempty staging directory: {store.stage}")
            entries = {}
        if args.command == "list":
            write_manifest(sys.stdout, entries, header)
            return
        paths, skipped = input_paths(args)
        if skipped and not paths:
            return 1
        if args.command == "add":
            if not paths:
                raise Error("add requires at least one file")
            selected = paths
        else:
            selected = select(entries, paths, args.all)
        if args.command in ("add", "restore"):
            root = Path(args.root).resolve(strict=True)
            store.check_root(root, selected)
        if args.command == "add":
            store.update("add", root, entries, selected, args.checksum, args.symlinks)
        elif args.command == "restore":
            restore(store, root, entries, selected, args.dry_run, not args.no_verify)
        elif args.command == "verify":
            return verify(store, entries, selected) or int(skipped)
        elif args.command == "rehash":
            if selected:
                store.rehash(entries, selected, args.checksum)
        elif args.command == "drop" and args.dry_run:
            remaining = {p for p, e in entries.items() if e.kind != "d"} - set(selected)
            for path in ordered(set(selected) | (ancestors(selected) - ancestors(remaining))):
                sys.stdout.write(row(path, entries[path]))
        elif selected:
            store.update("drop", None, entries, selected)
        return int(skipped)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError) as error:
        sys.exit(f"cfgstage: {error}")

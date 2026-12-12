"""Run the real CLI, stopping its process on one specific filesystem operation."""
import os
from pathlib import Path
import runpy
import sys


def run_until(when, operation, watched):
    # cfgstage installs leaves relative to an open directory. Match both the
    # directory and the name so a same-named file elsewhere cannot trip the cut.
    syscall, index, fd_key = {
        "publish": ("rename", 1, "dst_dir_fd"),
        "retire": ("rename", 0, "src_dir_fd"),
        "replace": ("replace", 1, "dst_dir_fd"),
        "unlink": ("unlink", 0, "dir_fd"),
    }[operation]
    original = getattr(os, syscall)

    def intercept(*args, **kwargs):
        path = Path(args[index])
        fd = kwargs.get(fd_key)
        if fd is not None:
            path = Path(os.readlink(f"/proc/self/fd/{fd}")) / path
        if path == watched and when == "before":
            os._exit(86)
        result = original(*args, **kwargs)
        if path == watched and when == "after":
            os._exit(86)
        return result

    setattr(os, syscall, intercept)
    runpy.run_path(sys.argv[0], run_name="__main__")


if __name__ == "__main__":
    when, operation, watched = sys.argv[1:4]
    sys.argv = sys.argv[4:]
    run_until(when, operation, Path(watched).resolve())

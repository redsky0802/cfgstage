# cfgstage

[简体中文](#简体中文) · [English](#english)

<a name="简体中文"></a>

cfgstage 用于归档和还原 Linux 配置。它从系统目录树中选取文件和符号链接，在暂存区保留原有的目录结构，并用清单记录还原所需的属性。

**配置路径必须以 `/` 开头。** 每个条目都用它在系统目录树中的绝对路径标识。例如，采集、校验和还原 `/etc/hosts` 时都写 `/etc/hosts`。命令行直接传入 `etc/hosts` 或 `./etc/hosts` 会报错，整条命令不执行。暂存副本和清单默认保存在当前工作目录下。

| 归档时一起保存 | 内容 |
| --- | --- |
| `./rootfs/` | 可编辑的暂存副本，例如 `./rootfs/etc/hosts` |
| `./rootfs.tsv` | 文件、链接及其父目录的类型、权限、数字 UID/GID 和可选的内容摘要 |

采集和还原可以用 `--root` 指定不同的系统根。同一个 `/etc/hosts` 条目，采集时用 `--root ./live` 就从 `./live/etc/hosts` 读取，还原时用 `--root ./restored` 就写入 `./restored/etc/hosts`。

普通用户可以编辑暂存副本。还原时，cfgstage 按清单设置原始属性，可以只还原一个文件，也可以选择整棵已收录的子树。

## 运行方式

cfgstage 是单文件脚本，在 Linux 上使用 Python 3.7 或更高版本的标准库。

**临时使用或在新系统上还原**　可随归档带上 `cfgstage.py`，直接用 Python 运行，无需安装。下文的 `cfgstage` 都可以替换为 `python3 /路径/cfgstage.py`。已有归档可直接跳到[还原配置](#还原配置)。

```sh
python3 ./cfgstage.py --help
```

**日常使用**　可以把脚本安装到 `/usr/local/bin`，平时运行 `cfgstage`，需要提权时运行 `sudo cfgstage`。

```sh
sudo install -Dm755 cfgstage.py /usr/local/bin/cfgstage
cfgstage --help
```

## 第一次归档

在一个仅自己可访问的空目录中运行以下命令。示例采集 `/etc/hosts`，校验暂存副本，最后用 `-n` 预览还原范围。

```sh
cfgstage add /etc/hosts
cfgstage list
cfgstage verify --all
cfgstage restore -n /etc/hosts
```

`list` 和还原预览都会列出 `/etc` 和 `/etc/hosts`，因为还原时也会设置父目录属性。`verify` 只报告 `/etc/hosts` 的校验结果。

**暂存权限**　暂存目录为 `0755`，普通文件和清单为 `0644`。私钥和口令文件的副本也会获得这一权限，外层工作目录宜设为 `0700`。需要提权读取原件时可使用 `sudo cfgstage add`，暂存副本和清单归 `SUDO_UID:SUDO_GID` 指定的用户所有。

## 维护暂存区

系统原件有改动时重新 `add`。如果改的是暂存副本，先审阅差异，再用 `rehash` 更新摘要。`verify` 比较的是暂存副本与清单中的摘要。即使系统原件已经改变，原来的副本仍可能显示 `OK`。

```mermaid
flowchart TD
    live["系统原件"] -->|add| store["暂存区"]
    edit["副本改动"] -->|rehash| store
    remove["停止跟踪"] -->|drop| store
    store -->|verify| review["核对改动"]
    review -->|确认后| archive["Git 或 tar"]
```

### 系统原件有改动（`add`）

在系统上修改了 `/etc/hosts`，或只改了它的权限、属主、属组时，重新采集该路径。

```sh
cfgstage add /etc/hosts
cfgstage verify /etc/hosts
```

每次 `add` 都会重新读取所选原件，按本次选项计算摘要，替换暂存副本，并在清单中更新文件和各级父目录的属性。即使内容相同，新的权限也会被记录。其他文件的副本和条目保留，但共享父目录的记录可能更新。若最初用 `--root` 或 `--stage` 指定过目录，重新采集时也要指向原来的位置。

**两边都改过时，先比较差异。** 重复 `add` 会覆盖副本上的编辑，cfgstage 不会自动合并。需要保留两边的改动时，可先手工合并到副本，再用 `rehash` 接受内容。若还要采集新的系统属性，请先另存编辑，再 `add`、合并并 `rehash`。

`add` 默认使用 SHA-256。先前使用 SHA-512 的文件若要沿用该算法，需再次指定 `--checksum sha512`。首次收录某个路径时，暂存区中同名的未跟踪文件会使采集失败。

### 批量采集

`add` 接受普通文件和末级符号链接。可用 `cfgstage add -T files.list` 重新采集整份列表。以下 `files.list` 每行列出一个路径。

```text
/etc/hosts
/etc/resolv.conf
```

`files.list` 是你准备的输入列表，`rootfs.tsv` 是 cfgstage 生成的还原清单。从列表删去一行，已收录的副本仍会保留。若列表中的系统原件已删除，`add` 会在发布前报错，旧归档保留。要从归档移除它，请使用 `drop`。

### 接受手工编辑（`rehash`）

如果改动来自 `rootfs/etc/hosts`，请先审阅副本，再更新这一项的摘要并复核。

```sh
cfgstage rehash /etc/hosts
cfgstage verify /etc/hosts
```

`rehash` 只更新清单中的摘要，保留副本和原始权限记录。若所选文件缺失或类型有误，整份旧清单会保留。`verify` 和 `rehash` 都可以在原系统离线时使用。

### 移出归档（`drop`）

如果决定从上面的归档中移除 `/etc/resolv.conf`，先用 `cfgstage drop -n /etc/resolv.conf` 预览。确认后运行 `cfgstage drop /etc/resolv.conf`。若以后还要按同一份 `files.list` 采集，记得同步删掉对应行。

`drop` 只清理暂存区和清单。若父目录下已无跟踪条目，其目录记录也会移除。实际目录为空时才删除，未跟踪的相邻文件会保留。`drop --all` 会留下暂存根和仅含表头的清单。

## 还原配置

在新机器或救援环境中，进入解包或检出后的目录。下面假定 `cfgstage.py`、`rootfs/` 和 `rootfs.tsv` 位于同一目录。还原只需要归档内容和兼容的脚本，原机器和 `files.list` 都可以离线。

```mermaid
flowchart TD
    source["暂存区"] --> check{"verify"}
    check -->|OK| preview["restore -n"]
    check -->|UNRECORDED| inspect["人工核实"]
    inspect -->|确认后| preview
    check -->|MISMATCH / ERROR| fix["排查并修正"]
    fix --> check
    preview -->|确认预览| write["restore"]
```

### 在新机器上直接运行

先查看清单并校验副本。逐项处理校验结果后，再预览还原范围。

```sh
python3 ./cfgstage.py list
python3 ./cfgstage.py verify --all
```

遇到 `UNRECORDED` 时，清单里没有可供比对的摘要，请另行核实文件内容。遇到 `MISMATCH` 或 `ERROR` 时，检查暂存副本、清单和文件类型，解决问题后重新校验。

`restore` 默认写入当前系统的 `/`。以下示例选择 `/etc/hosts`，把目标限制在新建目录内。若从救援系统还原到挂载在 `/mnt/target` 的系统分区，将两条命令的 `--root` 都设为 `/mnt/target` 即可。此时脚本和 Python 运行在救援系统中。

```sh
mkdir -m 700 restored
python3 ./cfgstage.py --root ./restored restore -n /etc/hosts
```

检查预览中的路径、权限和数字 UID/GID，确认它们适用于目标系统。还原属于 root 的文件和目录通常需要提权，请使用可信的脚本、暂存树和清单。确认后对同一目标执行还原。

```sh
sudo python3 ./cfgstage.py --root ./restored restore /etc/hosts
```

这会写入 `restored/etc/hosts`，并设置 `restored/etc` 的属性。已存在的共享父目录也会受影响，目标根 `restored/` 自身的属性保持原样。若要还原全部条目，预览和实际执行时都用 `--all` 替换路径参数。

### 预检和写入

`restore` 先预检整批所选条目。已有摘要不匹配时，它会在创建目录或替换文件之前退出。写入时会再次核对已有摘要，逐个原子替换文件，随后从最深一级开始设置目录属性。`-n` 无法验证实际写入权限。

没有摘要的条目可以直接还原。仅在明确需要部署尚未接受的编辑时使用 `restore --no-verify`。该选项跳过内容摘要比较，仍检查路径和类型，并保留清单中的原摘要。

## 操作中断后怎么办

| 现场情况 | 处理方式 |
| --- | --- |
| `add` 或 `drop` 中断，命令提示 `unfinished update` | 处理报错原因，以原先的权限对同一个暂存区运行 `cfgstage recover`。它会继续完成这次更新。 |
| `restore` 在实际写入时中断 | 部分文件可能已还原。处理原因后，以相同的目标根和文件选择重新执行 `restore`。 |

只要还有待完成的事务，包括 `list` 和 `verify` 在内的其他命令都会拒绝执行。若之前指定了 `--stage ./gateway`，请在原工作目录运行 `cfgstage --stage ./gateway recover`。没有待完成事务时，`recover` 直接成功返回。

进程中断时，暂存区可能只有部分文件已更新。请在事务完成后再提交或打包。单个文件的原子替换无法保证整批更新的原子性或断电持久性。

## 用 Git 或 tar 归档

**首次纳入 Git**　请在存放配置的 Git 仓库中执行。普通的 `git diff` 会略过未跟踪文件。确认 `rootfs/` 下的内容都需要归档后，先加入索引，再审阅待提交的内容。

```sh
git add -- rootfs/ rootfs.tsv
git diff --cached -- rootfs/ rootfs.tsv
```

**后续编辑**　对于已跟踪的副本，用 `git diff -- rootfs/etc/hosts` 查看手工编辑。确认后运行 `cfgstage rehash /etc/hosts`，用 `git diff -- rootfs.tsv` 检查摘要变化。将副本和清单一起加入索引并提交。

**打包**　通常只需保存 `rootfs/` 和 `rootfs.tsv`。若要在离线环境中直接还原，可把本次使用的脚本放在它们旁边，一起提交或打包。以下假设平时使用的是安装到 `/usr/local/bin` 的版本。tar 会收进 `rootfs/` 下的所有内容，包括 cfgstage 未跟踪的文件。

```sh
cp /usr/local/bin/cfgstage ./cfgstage.py
tar -czf gateway-config.tar.gz cfgstage.py rootfs/ rootfs.tsv
```

**跨平台检出**　在配置仓库的 `.gitattributes` 中加入 `rootfs/** -text`，可防止换行转换改变文件摘要。自定义暂存名时相应调整路径。`core.symlinks=false` 会把符号链接检出为普通文件，还原时即使指定 `--no-verify` 也会遇到类型错误。在 Windows 上可浏览和编辑归档。如需在 Windows 上运行 cfgstage，可在 WSL2 的 Linux 文件系统中重新克隆仓库。

## 用法参考

### 路径与选择范围

```text
cfgstage [--stage DIR] [--root ROOT] COMMAND [OPTIONS] [PATH ...]
```

全局选项放在子命令之前。

- `--stage DIR` 指定暂存目录，默认是当前目录下的 `./rootfs`。清单位于同级，名称追加 `.tsv`。暂存目录的父目录须已存在。首次采集可使用空目录或由脚本创建暂存目录。
- `--root ROOT` 指定 `add` 的来源或 `restore` 的目标，默认是 `/`。根目录须已存在。例如 `cfgstage --root ./live add /etc/hosts` 从 `live/etc/hosts` 采集。
- 命令行的 `PATH` 和 `-T` 列表中的每个条目都必须以 `/` 开头。重复的 `/` 和单独的 `.` 分量会被忽略，禁止使用 `..` 分量。校验 `./rootfs/etc/hosts` 时用 `cfgstage verify /etc/hosts`。
- `--root` 和 `--stage` 指定的目录、`-T` 指定的列表文件本身都可以使用相对于当前工作目录的路径。
- `-T FILE` 每行读一个路径，`-T -` 从标准输入读。空行忽略，空格和 `#` 是文件名的一部分。带换行的文件名可用 `-0 -T -` 配合 NUL 分隔的输入。
- 列表中的相对路径会逐条报错并跳过。标准错误会标出来源和行号（`-0` 模式为记录号）。其余有效路径照常处理，只要跳过了相对路径，命令就返回 1。若全部跳过，则不做任何改动。含 `..` 的绝对路径仍会使整条命令失败。
- 如需递归收录一棵实际目录树，可以在系统根为 `/` 时运行 `find /etc/example \( -type f -o -type l \) -print0 | cfgstage add -0 -T -`。若指定 `--root /mnt/system`，列表中应写 `/etc/example/file`，省去挂载点前缀 `/mnt/system`。
- `restore`、`drop`、`verify`、`rehash` 接受文件、已收录的目录或 `-T FILE`。也可单独指定 `--all`。选择 `/etc/net` 时会包含其子树中的已跟踪文件，邻近的 `/etc/network` 属于另一棵子树。
- 路径中间各级目录均须为实际目录。例如系统上的 `/var/run` 是目录链接时，可用其真实路径 `/run/...` 采集。清单中的末级链接可以指向文件、目录或尚不存在的目标。

| `add --symlinks` | 遇到末级链接时 |
| --- | --- |
| `preserve`（默认） | 保存链接本身及目标路径的原始字节，相对链接还原后仍是相对链接 |
| `skip` | 报告并跳过，继续收录其余文件。已收录的同名条目保留原副本和摘要。若所有输入都被跳过，暂存区不发生写入 |
| `error` | 报错并放弃本次收录，已准备好的其他文件也不会发布 |

### 摘要与校验结果

`add --checksum none` 关闭本次采集的摘要，也会清除所选条目之前的摘要。普通文件按内容的原始字节计算，符号链接按链接目标路径的字节计算，链接指向的文件内容不参与计算。

`rehash` 默认沿用各条目已记录的算法，缺少摘要时使用 SHA-256。也可用 `rehash --checksum sha512 /etc` 统一切换，或用 `rehash --checksum none PATH` 清除所选摘要。

`list` 只读清单，即使副本缺失也能列出记录。`verify` 逐项检查暂存副本，输出状态和以 JSON 引号包住的路径，遇到错误后继续检查剩余条目。

| 状态 | 含义 |
| --- | --- |
| `OK` | 暂存内容与清单中记录的摘要一致 |
| `MISMATCH` | 内容变化，标准错误给出预期值和实际值。请先审阅差异，再决定是否接受改动 |
| `UNRECORDED` | 条目存在、类型匹配，清单中没有摘要可比较 |
| `ERROR` | 缺失、不可读、类型错误等检查失败 |

对于有效选择，全部匹配时退出码为 0，空清单的 `verify --all` 也返回 0。出现后三种状态中的任意一种时返回 1。清单有误等操作错误也返回非零。

### 清单格式与兼容性

`rootfs.tsv` 是按路径原始字节排序的 ASCII 文本。v2 数据行有六列，以制表符分隔。示例最后一行的摘要对应目标字符串 `../absent`（无结尾换行）。

```text
# cfgstage-v2	type	mode	uid	gid	checksum	path (JSON string)
d	0750	0	0	-	"/etc"
f	0640	0	0	-	"/etc/example.conf"
l	0777	0	0	sha256:b5686f0fcc5670efa634e548d8e30ed5e9955450f1736d62b2cd64111162eff7	"/etc/link"
```

类型为目录 `d`、普通文件 `f`、符号链接 `l`。mode 是四位八进制，UID/GID 是十进制数字。目录的摘要列恒为 `-`。路径是 JSON 字符串，换行、制表符和非 ASCII 字节可往返。

旧 v1 清单可以直接 `list`、`restore`，其条目按未记录摘要处理。首次实际写入清单的 `add`、`drop` 或 `rehash` 自动写成 v2，未更新的旧文件条目保留原始属性，摘要为 `-`。要一次升级所有现存副本，可以运行 `cfgstage rehash --all`。旧版脚本只能读取 v1。

独立空目录、时间戳、ACL、扩展属性（包括 Linux capabilities）、硬链接关系和设备节点均不在保存范围内。

## 开发与许可

脚本依赖 Linux 的 `fcntl.flock`、`O_PATH` 和 `/proc/self/fd`。在项目目录运行完整的 CLI 回归测试，或按文件选择一组测试。

```sh
python3 -m unittest discover -s tests -v
python3 -m unittest tests.test_recovery -v
```

测试按采集与还原、摘要与清单、符号链接、事务恢复分组，共用临时根目录和子进程调用代码。事务测试在指定文件操作前后退出子进程，检查中断状态和重复恢复结果。

cfgstage 采用 [MIT 许可证](LICENSE)。单独分发 `cfgstage.py` 时，文件头也包含完整许可文本。

[返回顶部](#cfgstage)

---

<a name="english"></a>

cfgstage archives and restores Linux configuration files. It copies selected files and symlinks into a staging tree, preserving their directory structure, and records the attributes needed for restoration in a manifest.

**Configuration paths must start with `/`.** Each entry is identified by its absolute path within the system tree. Use `/etc/hosts` to capture, verify or restore that file. Passing `etc/hosts` or `./etc/hosts` directly on the command line aborts the entire command before any changes are made. By default, cfgstage saves the staging tree and manifest in the current working directory.

| Save both together | Contents |
| --- | --- |
| `./rootfs/` | Editable staged copies, such as `./rootfs/etc/hosts` |
| `./rootfs.tsv` | Type, mode, numeric UID/GID and optional checksums for the files and symlinks, plus the attributes of their parent directories |

Use `--root` to select different system roots for capture and restore. For the same `/etc/hosts` entry, `add` with `--root ./live` reads `./live/etc/hosts`, and `restore` with `--root ./restored` writes `./restored/etc/hosts`.

You can edit the staged copies as a regular user. When you restore a single file or a tracked subtree, cfgstage applies the original attributes from the manifest.

## Running cfgstage

cfgstage is a single Python script for Linux. It requires Python 3.7 or later and uses only the standard library.

**One-time use or recovery on a new system.** Include `cfgstage.py` in your archive and run it directly with Python. You can replace `cfgstage` in any example below with `python3 /path/to/cfgstage.py`. If you already have an archive, skip to [Restoring files](#restoring-files).

```sh
python3 ./cfgstage.py --help
```

**Regular use.** Install the script in `/usr/local/bin` to run it as `cfgstage` or, when you need elevated privileges, `sudo cfgstage`.

```sh
sudo install -Dm755 cfgstage.py /usr/local/bin/cfgstage
cfgstage --help
```

## Your first archive

Start in an empty directory that only you can access. These commands capture `/etc/hosts`, show the manifest, verify the staged copy and preview a restore with `-n`.

```sh
cfgstage add /etc/hosts
cfgstage list
cfgstage verify --all
cfgstage restore -n /etc/hosts
```

Both `list` and the restore preview show `/etc` and `/etc/hosts` because restoring a file also sets the attributes of its parent directories. `verify` reports only on `/etc/hosts`.

**Staging permissions.** Staged directories have mode `0755`. Regular files and the manifest have mode `0644`. This also applies to copies of private keys and password files, so keep the enclosing working directory private with mode `0700`. If reading the originals requires elevated privileges, use `sudo cfgstage add`. The staged copies and manifest will belong to the user identified by `SUDO_UID:SUDO_GID`.

## Maintaining the staging tree

Run `add` again if you changed the original on the system. If you edited the staged copy, review the changes before using `rehash` to update its checksum. `verify` compares staged copies with the checksums in the manifest. A staged file can still report `OK` after the original has changed on the system.

```mermaid
flowchart TD
    live["System file"] -->|add| store["Staging area"]
    edit["Staged edits"] -->|rehash| store
    remove["Stop tracking"] -->|drop| store
    store -->|verify| review["Review"]
    review -->|Approve| archive["Git or tar"]
```

### Capture changes on the system (`add`)

Run `add` again after changing `/etc/hosts` on the system, even if you only changed its mode, owner or group.

```sh
cfgstage add /etc/hosts
cfgstage verify /etc/hosts
```

Each `add` reads the selected originals again, computes checksums using the options for this invocation and replaces the staged copies. It refreshes the recorded attributes of the files and their parent directories, even when the file contents are identical. Other files keep their copies and manifest entries, though a shared parent directory may have updated attributes. If you originally used `--root` or `--stage`, point them at the same locations again.

**If both copies changed, compare them first.** Running `add` overwrites edits to the staged copy without merging them. To keep changes from both copies, merge them into the staged file and run `rehash`. If you also need to capture new system attributes, save your edits elsewhere first, run `add`, merge your edits back in and run `rehash`.

`add` defaults to SHA-256 on every invocation. To keep using SHA-512 for a file, specify `--checksum sha512` again. When first capturing a path, `add` refuses to overwrite an untracked file at that path in the staging tree.

### Capture a list of files

`add` accepts regular files and symlinks in the final path component. Use `cfgstage add -T files.list` to capture every path in a list like this one, with one path per line.

```text
/etc/hosts
/etc/resolv.conf
```

You supply `files.list` as input. cfgstage generates `rootfs.tsv` for restoration. Removing a line from the input list leaves the staged copy in place. If a listed file has disappeared from the system, `add` fails before publishing the update and preserves the previous archive. Use `drop` to remove the file from the archive.

### Accept edits to a staged copy (`rehash`)

After editing `rootfs/etc/hosts`, review your changes, then update and verify its checksum.

```sh
cfgstage rehash /etc/hosts
cfgstage verify /etc/hosts
```

`rehash` updates only the checksums in the manifest. It preserves the staged files and their recorded attributes. If any selected file is missing or has the wrong type, the entire previous manifest stays in place. Both `verify` and `rehash` work while the original system is offline.

### Remove files from the archive (`drop`)

To stop tracking `/etc/resolv.conf` in the example above, preview the change with `cfgstage drop -n /etc/resolv.conf`. Once you have checked the selection, run `cfgstage drop /etc/resolv.conf`. If you plan to reuse `files.list`, remove the corresponding line as well.

`drop` affects only the staging tree and manifest. When a directory has no tracked files left beneath it, cfgstage removes its manifest entry. It removes the directory on disk only if it is empty, preserving untracked files. `drop --all` leaves the staging root and a manifest containing only the header.

## Restoring files

On a new machine or in a rescue environment, change into the directory where you unpacked the archive or checked out the repository. The examples assume `cfgstage.py`, `rootfs/` and `rootfs.tsv` are together. A compatible script and the archived files are sufficient even if the original machine and `files.list` are unavailable.

```mermaid
flowchart TD
    source["Staging area"] --> check{"verify"}
    check -->|OK| preview["restore -n"]
    check -->|UNRECORDED| inspect["Check file"]
    inspect -->|Approve| preview
    check -->|MISMATCH / ERROR| fix["Fix issue"]
    fix --> check
    preview -->|Confirm preview| write["restore"]
```

### Run directly on a new machine

Inspect the manifest and verify the staged copies. Review each result before previewing the restore.

```sh
python3 ./cfgstage.py list
python3 ./cfgstage.py verify --all
```

For `UNRECORDED`, check the file contents separately because the manifest has no checksum to compare against. For `MISMATCH` or `ERROR`, inspect the staged copy, manifest and file type. Fix the problem and run `verify` again.

By default, `restore` writes to `/` on the current system. This example restores `/etc/hosts` into a new directory. If you are using a rescue system and the target filesystem is mounted at `/mnt/target`, use `--root /mnt/target` for both the preview and the restore. Python and the script run on the rescue system.

```sh
mkdir -m 700 restored
python3 ./cfgstage.py --root ./restored restore -n /etc/hosts
```

Check that the paths, modes and numeric UIDs/GIDs in the preview are appropriate for the target system. Restoring files and directories owned by root usually requires elevated privileges. Use a trusted script, staging tree and manifest. Once you have checked the preview, restore to the same target.

```sh
sudo python3 ./cfgstage.py --root ./restored restore /etc/hosts
```

This writes `restored/etc/hosts` and applies the recorded attributes to `restored/etc`. Existing parent directories shared with other files are also affected. The target root `restored/` keeps its own attributes. To restore everything, replace the path argument with `--all` in both commands.

### Preflight checks and writes

`restore` checks the entire selection before writing. If a recorded checksum does not match, it stops before creating directories or replacing files. During the write pass, cfgstage checks recorded checksums again and replaces each file atomically. It then applies directory attributes, starting with the deepest directories. A dry run with `-n` cannot establish whether the actual writes will succeed.

Entries without checksums can be restored directly. Use `restore --no-verify` only when you intend to deploy edits you have yet to accept. It skips checksum comparisons, still checks paths and file types, and preserves the recorded checksums.

## Recovering from an interruption

| What happened | How to proceed |
| --- | --- |
| An interrupted `add` or `drop` left an `unfinished update` | Fix the reported problem and run `cfgstage recover` on the same staging tree with the original privileges. This completes the pending update. |
| `restore` stopped while writing | Some files may already have been restored. Fix the problem and rerun `restore` with the same target root and selection. |

While an update is pending, all other commands, including `list` and `verify`, refuse to run. If you used `--stage ./gateway`, run `cfgstage --stage ./gateway recover` from the original working directory. With no pending update, `recover` exits successfully without doing any work.

A process interruption can leave the staging tree partially updated. Finish the update before committing or packing the archive. Individual file replacements are atomic. The batch as a whole can be interrupted, and data may be lost on power failure.

## Archiving with Git or tar

**First commit.** Run these commands in the Git repository where you keep your configurations. Plain `git diff` skips untracked files. Once you have checked that everything under `rootfs/` belongs in the archive, add the files to the index and review the proposed commit.

```sh
git add -- rootfs/ rootfs.tsv
git diff --cached -- rootfs/ rootfs.tsv
```

**Later edits.** For a tracked copy, review your changes with `git diff -- rootfs/etc/hosts`. Run `cfgstage rehash /etc/hosts` to accept them and inspect the checksum change with `git diff -- rootfs.tsv`. Add the copy and manifest to the index and commit them together.

**Creating a tar archive.** Normally you only need to save `rootfs/` and `rootfs.tsv`. For an offline restore, you can include the script you used alongside them in Git or in the tar archive. This example assumes you installed the script in `/usr/local/bin`. The tar archive includes everything under `rootfs/`, including files that cfgstage does not track.

```sh
cp /usr/local/bin/cfgstage ./cfgstage.py
tar -czf gateway-config.tar.gz cfgstage.py rootfs/ rootfs.tsv
```

**Cross-platform checkouts.** Add `rootfs/** -text` to `.gitattributes` in the configuration repository to prevent line-ending conversions from changing file checksums. Adjust the path for a custom staging directory. With `core.symlinks=false`, Git checks out symlinks as regular files, which fail the type check even with `--no-verify`. You can view and edit the archive on Windows. To run cfgstage there, clone the repository onto the Linux filesystem in WSL2.

## Command reference

### Paths and selection

```text
cfgstage [--stage DIR] [--root ROOT] COMMAND [OPTIONS] [PATH ...]
```

Place global options before the subcommand.

- `--stage DIR` selects the staging directory, which defaults to `./rootfs` in the current working directory. Its sibling manifest has the same name with `.tsv` appended. The parent directory must exist. For the first capture, use an empty staging directory or let cfgstage create it.
- `--root ROOT` sets the source for `add` or the destination for `restore`. It defaults to `/` and must already exist. For example, `cfgstage --root ./live add /etc/hosts` reads `live/etc/hosts`.
- Both `PATH` arguments and entries in a `-T` list must start with `/`. Repeated slashes and `.` components are ignored. A `..` component is invalid. To check `./rootfs/etc/hosts`, run `cfgstage verify /etc/hosts`.
- The directories passed to `--root` and `--stage` and the list file passed to `-T` can be relative to the current working directory.
- `-T FILE` reads one path per line. Use `-T -` to read standard input. Empty lines are ignored. Spaces and `#` are part of filenames. For paths containing newlines, use `-0 -T -` with NUL-delimited input.
- cfgstage skips each relative path in a list and reports its source and line number (record number with `-0`) on standard error. It processes the remaining valid paths and exits with status 1 if it skipped any relative paths. If all paths are skipped, nothing changes. An absolute path containing `..` still aborts the entire command.
- To capture a directory tree recursively with `/` as the source root, run `find /etc/example \( -type f -o -type l \) -print0 | cfgstage add -0 -T -`. With `--root /mnt/system`, list `/etc/example/file`, omitting the mount point prefix `/mnt/system`.
- `restore`, `drop`, `verify` and `rehash` accept individual files, tracked directories or `-T FILE`. Use `--all` on its own to select everything. Selecting `/etc/net` includes its tracked descendants and leaves the neighboring `/etc/network` subtree alone.
- Every intermediate path component must be a real directory. If `/var/run` is a symlink, for example, capture its files under `/run/...` instead. A symlink at the end of a path can point to a file, a directory or a missing target.

| `add --symlinks` | Handling a symlink in the final path component |
| --- | --- |
| `preserve` (default) | Save the link and the original bytes of its target path. Relative links stay relative when restored. |
| `skip` | Report the link and continue with the remaining files. An existing copy and its checksum are preserved. If all inputs are skipped, the staging tree and manifest stay as they were. |
| `error` | Reject the capture before publishing any of the prepared files. |

### Checksums and verification results

`add --checksum none` disables checksums for this capture and clears any existing checksums on the selected entries. Regular files are hashed over their raw contents. Symlinks are hashed over the bytes of the target path, without following the link.

By default, `rehash` reuses each entry's recorded algorithm and falls back to SHA-256 when there is no checksum. Use `rehash --checksum sha512 /etc` to switch a subtree to SHA-512 or `rehash --checksum none PATH` to clear checksums for a selection.

`list` reads the manifest alone, so it can show records even when the corresponding copies are missing. `verify` checks each staged copy, prints its status and JSON-quoted path, and continues after individual failures.

| Status | Meaning |
| --- | --- |
| `OK` | The staged contents match the recorded checksum. |
| `MISMATCH` | The contents have changed. Standard error shows the expected and actual checksums. Review the differences before accepting the change. |
| `UNRECORDED` | The entry exists and has the expected type, but the manifest has no checksum for it. |
| `ERROR` | The check failed, for example because the file is missing, unreadable or of the wrong type. |

For a valid selection, `verify` exits with status 0 if all checksums match. `verify --all` also returns 0 for an empty manifest. Any of the other three statuses causes an exit code of 1. Operational errors such as an invalid manifest also produce a nonzero exit code.

### Manifest format and compatibility

`rootfs.tsv` is an ASCII text file sorted by the raw bytes of each path. Each v2 data row has six tab-separated fields. The checksum on the last line below covers the target string `../absent` without a trailing newline.

```text
# cfgstage-v2	type	mode	uid	gid	checksum	path (JSON string)
d	0750	0	0	-	"/etc"
f	0640	0	0	-	"/etc/example.conf"
l	0777	0	0	sha256:b5686f0fcc5670efa634e548d8e30ed5e9955450f1736d62b2cd64111162eff7	"/etc/link"
```

The type is `d` for a directory, `f` for a regular file or `l` for a symlink. The mode uses four octal digits. UIDs and GIDs are decimal numbers. Directories always have `-` in the checksum field. JSON strings preserve paths containing newlines, tabs and non-ASCII bytes.

`list` and `restore` can read v1 manifests directly. Their entries are treated as having no recorded checksums. The first `add`, `drop` or `rehash` that writes the manifest upgrades it to v2. Untouched file entries retain their original attributes and have `-` for the checksum. Run `cfgstage rehash --all` to record checksums for all existing copies at once. Older versions of the script can only read v1.

The manifest omits standalone empty directories, timestamps, ACLs, extended attributes (including Linux capabilities), hard link relationships and device nodes.

## Development and license

The script relies on `fcntl.flock`, `O_PATH` and `/proc/self/fd` on Linux. From the project directory, run the entire CLI regression suite or select one test module.

```sh
python3 -m unittest discover -s tests -v
python3 -m unittest tests.test_recovery -v
```

The tests cover capture and restore, checksums and manifests, symlinks, and transaction recovery. They share helpers for temporary roots and subprocesses. Recovery tests stop a subprocess immediately before or after a specific filesystem operation, then check the interrupted state and the results of repeated recovery.

cfgstage is distributed under the [MIT License](LICENSE). The header of `cfgstage.py` includes the full license text so you can distribute the script on its own.

[Back to top](#cfgstage)

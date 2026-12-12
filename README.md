# cfgstage

cfgstage 把选定的 Linux 配置文件复制到可编辑的暂存目录，并用一份清单记录还原时需要的文件属性。

| 归档时一起保存 | 内容 |
| --- | --- |
| `rootfs/` | 按原路径存放的文件和符号链接，例如 `rootfs/etc/hosts` |
| `rootfs.tsv` | 文件、链接及其父目录的类型、权限、数字 UID/GID 和可选的内容摘要 |

暂存副本可由普通用户编辑。还原时，cfgstage 按清单设置原始属性，可以只还原一个文件，也可以选择整棵已收录的子树。

## 运行方式

cfgstage 是单文件脚本，在 Linux 上使用 Python 3.7 或更高版本的标准库。

**临时使用或在新系统上还原**　可随归档带上 `cfgstage.py`，直接用 Python 运行，无需安装。下文的 `cfgstage` 都可以替换为 `python3 /路径/cfgstage.py`。默认暂存区在**当前工作目录**下。已有归档可直接跳到[还原配置](#还原配置)。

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

按改动发生的位置选择命令。`verify` 比较的是暂存副本与清单中的摘要。即使系统原件已经改变，原来的副本仍可能显示 `OK`。

```mermaid
flowchart TD
    live["首次采集或系统原件更新"] -->|add| store["rootfs/ 和 rootfs.tsv"]
    edit["手工修改并审阅暂存副本"] -->|rehash 仅更新摘要| store
    remove["决定不再收录某个文件"] -->|drop| store
    store -->|verify| review["检查校验结果和文件差异"]
    review -->|确认后| archive["提交到 Git 或打包"]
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
    source["解包或检出归档"] --> check{"verify 的结果"}
    check -->|OK| preview["restore -n 预览路径和属性"]
    check -->|UNRECORDED| inspect["另行核实无摘要的条目"]
    inspect -->|确认后| preview
    check -->|MISMATCH 或 ERROR| fix["检查副本、清单和文件类型"]
    fix -->|修正后重新校验| check
    preview -->|确认范围和权限| write["restore 写入目标系统"]
```

### 在新机器上直接运行

先查看清单并校验副本。若结果中有多种状态，请逐项处理。

```sh
python3 ./cfgstage.py list
python3 ./cfgstage.py verify --all
```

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
- `etc/hosts` 和 `/etc/hosts` 指向同一条目。路径中禁止 `..` 分量。
- `-T FILE` 每行读一个路径，`-T -` 从标准输入读。空行忽略，空格和 `#` 是文件名的一部分。带换行的文件名可用 `-0 -T -` 配合 NUL 分隔的输入。
- 如需递归收录一棵实际目录树，可以在系统根为 `/` 时运行 `find /etc/example \( -type f -o -type l \) -print0 | cfgstage add -0 -T -`。对自定义根，请向脚本传入相对该根的路径。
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

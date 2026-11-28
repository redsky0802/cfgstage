# cfgstage

cfgstage 把选定的 Linux 配置文件收进普通用户可编辑的目录，并单独记录恢复所需的权限、数字 UID/GID 和可选的内容摘要。例如，系统里的 `/etc/nftables.conf` 暂存为 `rootfs/etc/nftables.conf`。将 `rootfs/` 和 `rootfs.tsv` 一并提交给 Git，或放进同一个归档，就可以在以后恢复其中任意一部分。

| 命令 | 读取 | 写入 |
| --- | --- | --- |
| `add` | 系统原件及其父目录 | 暂存副本和清单；重复采集会覆盖所选副本上的编辑 |
| `list` | 清单 | 在标准输出显示清单 |
| `verify` | 暂存副本和清单 | 在标准输出逐项报告校验结果 |
| `rehash` | 暂存副本和清单 | 只更新所选条目的摘要，适合接受手工编辑 |
| `restore` | 暂存副本和清单 | 目标系统中的文件、链接及其父目录属性 |
| `drop` | 清单 | 清理所选暂存副本、清单条目和空目录 |
| `recover` | 中断的暂存事务 | 继续完成该次 `add` 或 `drop` |

## 快速体验

从本项目目录运行下面的示例。源系统和还原目标都是临时目录，整个流程可用普通用户完成。

```sh
tool=$(realpath ./cfgstage.py)
lab=$(mktemp -d)
cd "$lab" || exit 1
mkdir -p live/etc/demo restored
printf 'port=8080\n' > live/etc/demo/service.conf
chmod 0750 live/etc/demo
chmod 0640 live/etc/demo/service.conf
ln -s service.conf live/etc/demo/current
printf '%s\n' /etc/demo/service.conf /etc/demo/current > files.list

python3 "$tool" --root "$lab/live" add -T files.list
python3 "$tool" list
python3 "$tool" verify --all
stat -c '%a %n' rootfs/etc/demo rootfs/etc/demo/service.conf
# 755 rootfs/etc/demo
# 644 rootfs/etc/demo/service.conf

git init -q
git add -- files.list rootfs rootfs.tsv
printf 'port=8443\n' > rootfs/etc/demo/service.conf
git diff -- rootfs/etc/demo/service.conf
python3 "$tool" rehash /etc/demo/service.conf
git diff -- rootfs.tsv
git add -- rootfs/etc/demo/service.conf rootfs.tsv

python3 "$tool" --root "$lab/restored" restore -n /etc/demo
python3 "$tool" --root "$lab/restored" restore /etc/demo
stat -c '%a %n' restored/etc/demo restored/etc/demo/service.conf
# 750 restored/etc/demo
# 640 restored/etc/demo/service.conf
cat restored/etc/demo/service.conf
# port=8443
readlink restored/etc/demo/current
# service.conf
```

此时可以执行 `git commit` 保存已审阅的版本。若要演示清理，可运行 `python3 "$tool" drop /etc/demo/current`。源系统和还原目标中的链接都会保留，暂存的 `service.conf` 也会保留。

## 安装、暂存位置与权限

需要 Linux、Python 3.7 或更高版本及标准库。脚本使用 `fcntl.flock`、`O_PATH` 和 `/proc/self/fd`。可以直接运行 `python3 cfgstage.py --help`。日常使用建议安装到 `/usr/local/bin`。平时运行 `cfgstage`，需要提权时运行 `sudo cfgstage`。

```sh
sudo install -Dm755 cfgstage.py /usr/local/bin/cfgstage
cfgstage --help
```

下文假定 `cfgstage` 已在 `PATH` 中。全局选项放在子命令之前：

```text
cfgstage [--stage DIR] [--root ROOT] COMMAND [OPTIONS] [PATH ...]
```

- `--stage` 默认为当前工作目录下的 `./rootfs`。清单位于同级的 `rootfs.tsv`。指定 `--stage ./gateway` 时，清单相应为 `./gateway.tsv`。父目录须已存在，首次采集可使用空目录或由脚本创建目录。
- `--root` 默认为 `/`。`add` 从这里采集，`restore` 向这里写入。自定义根目录须已存在。`verify` 和 `rehash` 只读取暂存区，可以在原系统离线时使用。
- 具有读取权限即可采集。暂存目录使用 `0755`、普通文件与清单使用 `0644`。通过 `sudo` 采集时，副本和清单归 `SUDO_UID:SUDO_GID` 所指的调用用户所有。恢复任意数字属主通常需要 root。使用特权运行时请选择自己信任的脚本、暂存目录和清单。
- 私钥或口令文件暂存后也会变成 `0644`。包含此类文件的外层工作目录应限制访问，例如使用 `0700`，并选择合适的 Git 远端。摘要不会隐藏文件内容。

## 文件选择与符号链接

`add` 接收普通文件和末级符号链接。每一级实际父目录都随文件收录，根本身除外。命令行路径统一相对于 `--root` 解释，`etc/hosts` 与 `/etc/hosts` 等价。`..` 路径分量会报错。

- 使用 `-T FILE` 每行读一个路径；`-T -` 从标准输入读。空行忽略，空格和 `#` 是文件名的一部分。带换行的文件名可用 `-0 -T -` 配合 NUL 分隔的输入。
- 如需递归收录一棵实际目录树，可以在系统根为 `/` 时运行 `find /etc/example \( -type f -o -type l \) -print0 | cfgstage add -0 -T -`。对自定义根，请向脚本传入相对该根的路径。
- `restore`、`drop`、`verify`、`rehash` 接受单个文件、已收录的目录、`-T FILE` 或 `--all`。选 `/etc/net` 会选中该子树中的已跟踪文件，邻近的 `/etc/network` 属于另一棵子树。
- 路径中间各级目录均须为实际目录。例如系统上的 `/var/run` 是目录链接时，可用其真实路径 `/run/...` 采集。清单中的末级链接可以指向文件、目录或尚不存在的目标。

| `add --symlinks` | 遇到末级链接时 |
| --- | --- |
| `preserve`（默认） | 保存链接本身及其目标路径原始字节；相对链接恢复后仍是相对链接 |
| `skip` | 报告并跳过，继续收录其余文件。已收录的同名条目保留原副本和摘要。若所有输入都被跳过，暂存区不发生写入 |
| `error` | 报错并放弃本次收录，已准备好的其他文件也不会发布 |

## 校验与编辑

`add` 每次默认使用 SHA-256；`--checksum sha512` 选择 SHA-512，`--checksum none` 关闭本次收录的摘要。刷新已有条目时，新设置作用于该条目。因此，显式指定 `none` 也会清除旧摘要。每个条目独立选择算法。普通文件按原始字节计算；符号链接按目标路径的字节计算，不穿过链接读取内容。例如，改动链接指向的配置文件只会改变该配置文件的摘要。

```sh
cfgstage add --checksum sha512 /etc/hosts
cfgstage verify /etc/hosts
# 编辑 rootfs/etc/hosts 并审阅差异
git diff -- rootfs/etc/hosts
cfgstage rehash /etc/hosts
git diff -- rootfs.tsv
```

`rehash` 默认沿用各条目已记录的算法，缺少摘要时使用 SHA-256。也可用 `rehash --checksum sha512 /etc` 统一切换，或用 `rehash --checksum none PATH` 清除所选摘要。它只替换清单，不修改副本或原始权限记录。选中的文件缺失或类型错误时，整份旧清单保留。

`verify` 逐项输出状态和以 JSON 引号包住的路径。它会继续处理其余所选文件：

| 状态 | 含义 |
| --- | --- |
| `OK` | 暂存内容与清单中记录的摘要一致 |
| `MISMATCH` | 内容变化；标准错误给出预期值和实际值 |
| `UNRECORDED` | 条目存在、类型匹配，清单中没有摘要可比较 |
| `ERROR` | 缺失、不可读、类型错误等检查失败 |

对于有效选择，全部匹配时退出码为 0（空清单的 `--all` 也返回 0）；存在后三种状态中的任意一种时返回 1。清单有误或文件不可访问等操作错误也返回非零。`list` 只读取清单，即使副本缺失，也可以列出已记录的信息。

## 恢复、预览与删除

```sh
cfgstage --root ./restored restore -n /etc/hosts
cfgstage --root ./restored restore /etc/hosts
cfgstage --root ./restored restore --no-verify /etc/hosts
cfgstage drop -n /etc/hosts
```

`restore` 先检查整批所选条目，包括已有摘要；预检发现不匹配会在创建目录或替换文件前退出。实际写入时还会核对送往目标的字节。文件在目标同目录准备好内容、属主、权限后逐个原子替换；随后从最深一级开始恢复目录属性。后续 I/O 或权限错误可能留下部分已恢复的文件，修正原因后可重新执行。恢复一个文件也会对路径上的已存在目录恢复记录的属性，包括与其他文件共享的目录；`--root` 自身不在清单内。

无摘要的条目可直接恢复。临时部署尚未接受的编辑时，`restore --no-verify` 跳过内容摘要比较，路径与类型检查仍然生效，清单中的摘要保留原值。`restore -n` 执行预检并输出将处理的条目，不测试实际写入权限。

`drop` 从暂存区清理选中的文件，只移除已经无用的目录记录，实际目录为空才删除。未跟踪的相邻文件仍保留。`drop --all` 会留下暂存根和仅含表头的清单。若 `add` 或 `drop` 中断后提示有待完成的事务，请处理报错原因，再以原先的权限和同一 `--stage` 执行 `cfgstage recover`。

## 清单与 v1 兼容性

`rootfs.tsv` 是按路径原始字节排序的 ASCII 文本。v2 数据行有六列，以制表符分隔。以下最后一行的摘要对应目标字符串 `../absent`（无结尾换行）：

```text
# cfgstage-v2	type	mode	uid	gid	checksum	path (JSON string)
d	0750	0	0	-	"/etc"
f	0640	0	0	-	"/etc/example.conf"
l	0777	0	0	sha256:b5686f0fcc5670efa634e548d8e30ed5e9955450f1736d62b2cd64111162eff7	"/etc/link"
```

类型为目录 `d`、普通文件 `f`、符号链接 `l`。mode 是四位八进制，UID/GID 是十进制数字。目录的摘要列恒为 `-`。路径是 JSON 字符串，换行、制表符和非 ASCII 字节可往返。

旧 v1 清单可以直接 `list`、`restore`，其条目按未记录摘要处理。首次实际写入清单的 `add`、`drop` 或 `rehash` 自动写成 v2，未选择的旧条目保留原始属性，摘要为 `-`。要一次升级所有现存副本，可以运行 `cfgstage rehash --all`。旧版脚本只能读取 v1。

## Git、打包与平台

- 将暂存树和清单一并纳入 Git。保留 `files.list` 可以重做同一组采集。若要打包，可在它们的父目录运行 `tar -czf gateway-config.tar.gz rootfs/ rootfs.tsv`，解包后用 `--root` 选择部署目标。
- 需要跨平台检出时，可在**存放配置副本的仓库**的 `.gitattributes` 中加入 `rootfs/** -text`（自定义暂存名时相应调整），避免 Git 的换行转换改变普通文件的校验结果。
- cfgstage 在 Linux 上采集和恢复。Windows 可以浏览、编辑或提交配置；Git 在 `core.symlinks=false` 时会把符号链接检出成仅含目标文本的普通文件。该工作树用于恢复时会遇到类型错误，`--no-verify` 也保留这项检查。可在 WSL2 的 Linux 文件系统中重新克隆仓库并运行。原生 Windows 和 Git Bash/MSYS2 的执行环境不在支持范围。
- 保存范围为文件内容、链接目标、传统 Unix 权限位及数字 UID/GID。独立空目录、时间戳、ACL、扩展属性（包括 Linux capabilities）、硬链接关系和设备节点不在清单内。跨主机恢复时，请确认数字 UID/GID 在目标机上的含义。

## 测试与许可

回归测试使用 Python 标准库和临时目录：

```sh
python3 -m unittest discover -s tests -v
```

cfgstage 采用 [MIT 许可证](LICENSE)。单独分发 `cfgstage.py` 时，文件头也包含完整许可文本。

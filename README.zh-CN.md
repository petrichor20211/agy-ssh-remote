# agy-ssh-remote

**让 Antigravity 像在本地项目里一样在远程服务器上干活。**

[English](README.md)

`ssh-remote` 是一个 Antigravity（`agy`）插件，从 [claude-ssh-remote](https://github.com/petrichor20211/claude-ssh-remote) 和 [pi-ssh-remote](https://github.com/petrichor20211/pi-ssh-remote) 移植。连上服务器之后，agent 自己的 `run_command`、`read_file`、`write_file`、`edit_file` 工具都在服务器上执行，不用再拼 `ssh user@host "cd ... && ..."`，也不用先把代码拷回本机。

```text
连到 root@gpu-box -p 2202，进入 /srv/training。
查一下上一次训练为什么失败，修好，后台重新跑起来。
```

## 安装

```sh
git clone https://github.com/petrichor20211/agy-ssh-remote
cd agy-ssh-remote && ./install.sh
```

`install.sh` 把这个目录链接到 `~/.gemini/config/plugins/ssh-remote`，并用服务器脚本的绝对路径生成 `mcp_config.json`（`--copy` 改为复制，`--uninstall` 卸载）。下一次 `agy` 会话自动加载；用 `agy plugin validate ~/.gemini/config/plugins/ssh-remote` 检查。

要求：

- 本机：`python3`（3.8 以上）和 OpenSSH。必须用密钥登录（`ssh-copy-id -p PORT user@host`），插件不输密码。
- 服务器：`bash`、`cat`、`stat`、`mkdir`、`dirname`。

## 用法

agent 用 `remote` 工具管理连接（MCP 服务器名 `ssh-remote_ssh-remote`，工具名 `remote`）。直接说人话即可："连到 root@10.0.0.21 -p 30470，进 /srv/app"。`/ssh` skill 向 agent 说明各动作。

| 动作 | 作用 |
|---|---|
| `connect` `target="[user@]host [-p PORT] [-i KEY] [-J JUMP]"` | 连接、保存服务器、把工具路由过去（`-J` 走跳板机，同 `ssh -J`） |
| `connect`（不带 target）· `connect` `target="user@host:port"` | 重连上一个服务器 · 连一个已保存的服务器 |
| `status` · `config` | 看当前连接 · 列出已保存的服务器 |
| `cd` `path=PATH` | 切换远程工作目录（保存为该服务器的默认目录） |
| `exec` `command=COMMAND` | 远程执行一条命令并返回输出 |
| `note` `text=TEXT` · `text="--clear"` | 设置或清除服务器标签 |
| `memory` · `memory` `text=TEXT` · `text="--clear"` | 读取、追加、清空记忆（global 模式下是共享记忆，server 模式下是该服务器的记忆） |
| `memory` `global=true` ... | 对所有服务器都生效的全局记忆 |
| `memory` `mode="global"\|"server"` | 设记忆模式：`global`（默认）所有服务器共用一份，`server` 每台一份 |
| `forward` `specs=["LPORT:HOST:RPORT", ...]` | 启动端口转发（或已保存的转发）；工具回到本地 |
| `unforward` | 停止转发 |
| `on` | `forward` 之后把工具重新路由到服务器 |
| `reload` · `off` | 重连 · 断开并回到本地 |

## 工作原理

- **run_command**：`PreToolUse` hook 把 `CommandLine` 改写成一条 `ssh` 命令，在远程 cwd 里用 `bash -lc` 执行，Antigravity 自己的超时、后台运行和输出处理照常工作。命令里的 `cd` 会带到后面的命令：包装脚本在服务器上把最终目录写进一个文件，`PostToolUse` hook 读回来。
- **read_file / write_file / edit_file**：`PreToolUse` hook 把远程文件取到本地镜像（放在会话的 artifact 目录下），把 `Path` 指向镜像；写或改之后，`PostToolUse` hook 把镜像推回服务器，并把结果文本里的路径改成远程路径。本地工作区下的路径映射到远程 cwd；`~/.gemini` 下的路径（Antigravity 自己的数据）留在本地。
- **连接**：同一会话里的调用共用该会话的 OpenSSH ControlMaster socket（`~/.ssh/agy-r-<hash8>-%C`），每次调用都很快，断开一个会话不会关掉另一个会话的隧道。连接断了，下一次调用会重新建立。
- **上下文**：连接期间 `PreInvocation` hook 每次连接注入一条系统消息：工具在哪台服务器的哪个目录执行，加上全局记忆和（server 模式下）该服务器的记忆。
- **审批**：被改写的调用返回 `decision: allow`，包装后的 `ssh` 命令不再弹审批。agent 在本地跑的其他命令仍走你的权限规则。

## 状态存在哪

已保存的服务器、标签、默认目录、转发和记忆在 `~/.config/agy-ssh-remote/config.json`；各会话的当前连接在旁边的 `sessions/<id>.json`（用 `AGY_SSH_REMOTE_DATA` 改目录）。服务器记忆按 `user@host` 存，同一主机不同端口共用。不保存密码和密钥，只保存 `-i` 给出的路径。

每个 `agy` 会话各自维护活动连接与 ControlMaster socket，并发会话互不干扰。

## 安全

- 第一次连接自动接受服务器的 host key（`StrictHostKeyChecking=accept-new`），之后 key 变了就拒绝连接。
- 连接期间 agent 可以在服务器上不经询问执行任何命令。只连你能接受这一点的服务器。

## 限制

- 只支持密钥登录；不展开 `~/.ssh/config` 别名（ProxyJump 用 `-J`）。
- 超过 4 MB 的文件不走文件工具，用 `run_command`。
- 工具结果里带有 Antigravity 的提示"hook 改写了 CommandLine / Path"。注入的上下文会告诉 agent 这是什么意思。
- `agy --sandbox`（Orca 启动 Antigravity chat 的方式）下，改写后的 `ssh` 在终端沙箱里运行。沙箱是否放行 ssh 尚未测试；在 `config.json` 里写 `"bypassSandbox": true` 会给改写后的调用加 `BypassSandbox`，Antigravity 可能会要求你批准。

## 开发

见 [CLAUDE.md](CLAUDE.md)。版本记录在 [CHANGELOG.md](CHANGELOG.md)。

MIT License.

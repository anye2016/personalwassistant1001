# Windows 启动脚本修复说明（1.0.1）

## 1. 现象

用户在 Windows 双击 `start.bat` 后，命令行出现：

```text
Active code page: 65001
'on' is not recognized as an internal or external command
thon.exe" ( ... is not recognized as an internal or external command
'...' (乱码) is not recognized as an internal or external command
The system cannot find the path specified.
'...网络可先执行：' is not recognized ...
'install' is not recognized ...
The system cannot find the path specified.
'...动打开' is not recognized ...
'...务已停止。' is not recognized ...
Press any key to continue . . .
```

同时中文提示显示为乱码。

## 2. 根因

主因不是 Python，也不是依赖，而是 **`start.bat` 的文件格式与 cmd 的解析方式不兼容**。

| 层级 | 根因 | 说明 |
| --- | --- | --- |
| 1. 换行符 | `start.bat` 以 **LF** 保存，而 Windows `cmd.exe` 需要 **CRLF** | 打包时按 Unix 文本处理，zip 原样保留了 LF。cmd 逐行解析时会把一行拆坏，导致 `@echo off`、`if (...)`、`python.exe` 路径等被截断。 |
| 2. 编码 | 文件是 **UTF-8 无 BOM**，但 cmd 默认按系统 ANSI 代码页（中文 Windows 为 GBK/cp936）读取批处理字节 | 中文 `echo` 被按 GBK 解释，出现乱码；多字节字符被拆开后，残片被当成命令执行。 |
| 3. chcp | 脚本先执行 `chcp 65001`，再输出 UTF-8 中文 | `chcp` 只改变控制台代码页，**不会把批处理文件从 UTF-8 转成 cmd 能正确解析的编码**；反而让“文件字节”和“控制台代码页”不一致。LF 损坏后 `>nul` 重定向也失效，所以打印了 `Active code page: 65001`。 |
| 4. 路径 | `%~dp0` / venv / python 路径在损坏行中没有稳定加引号 | 路径含空格或中文时触发 `The system cannot find the path specified.`。 |
| 5. 结构 | 原脚本大量使用 `if (...)` 括号块包中文 echo 与 `if errorlevel` | 行被 LF 拆坏后，括号块结构错乱，`install`、`pause`、`exit` 等片段被当作独立命令。 |

## 3. 截图报错逐类对应

| 截图中的报错 | 对应根因 |
| --- | --- |
| `'on' is not recognized ...` | `@echo off` 被 LF 拆坏，残片 `on` 被当成命令；同时 `echo` 没有被关闭。 |
| `thon.exe" (` | 含 `.venv\Scripts\python.exe` 的 `if exist (...)` 行被截断，`python.exe` 只剩 `thon.exe`，后面的 `(` 成为独立命令。 |
| `'网络可先执行：'`、`'动打开'`、`'务已停止。'` | UTF-8 中文按 GBK 解码后被拆成残片（如“浏览器会自动打开”“服务已停止”被截断），残片被当作命令。 |
| `'install' is not recognized` | `pip install` 所在行被 LF 拆开，`install` 落在新行首。 |
| `The system cannot find the path specified.` | 被拆坏的 `cd` / venv / python 路径，加上未稳定加引号的 `%~dp0`。 |
| `Active code page: 65001` | `chcp 65001 >nul` 的重定向因行损坏失效，chcp 正常输出了提示。 |
| `Press any key to continue . . .` | 原脚本最后有 `pause`；这是正常的停留，不是新错误。 |

## 4. 修复内容

`start.bat` 已重写为 Windows 专用健壮版本：

1. **ASCII-only**：全部提示改为英文，避免中文在 cmd/GBK 下的编码风险；不再依赖 `chcp` 显示中文。
2. **纯 CRLF**：文件使用 `\r\n`，无 BOM；`@echo off` 为第一行。
3. **路径安全**：`cd /d "%~dp0"`；`APP_DIR`、`VENV_DIR`、`VENV_PY`、`requirements.txt`、`run.py` 全部加引号。
4. **Python 探测**：依次尝试 `py -3`、`python`、`python3`，每个都执行 `sys.version_info >= (3, 10)` 检查；全部失败时给出英文错误与安装链接。
5. **venv 处理**：已有 `.venv` 但 Python < 3.10 时自动重建；重建失败给出明确提示。
6. **依赖安装**：只在没有 `.venv\installed` 时安装；失败时提示网络与国内镜像命令。
7. **错误停留**：成功启动后服务停止会 `pause`；所有错误路径 `goto :fail` 后 `pause`，双击窗口不会一闪而过。
8. **退出码**：保留 Python 退出码；启动失败固定返回 1。
9. **`chcp 65001 >nul 2>&1`**：保留但仅用于让 Python 的中文控制台输出可读；批处理本身没有中文，不会再出现编码冲突。

`start.sh` / `start.command` 同步检查：

- 均为 LF、无 BOM；
- 均以 `#!/usr/bin/env bash` 开头；
- `start.sh`、`start.command` 保留可执行位；
- 打包时 zip 保留 LF 与权限（由校验脚本断言）。

## 5. 打包方式与校验

打包改用 `tools/build_release.py`（Python `zipfile`）：

1. **保留字节**：直接写入源文件原始字节，`.bat` 的 CRLF 与 `.sh` 的 LF 不会被打包工具转换。
2. **保留权限**：把 `st_mode` 写入 `external_attr`，解压后 `start.sh` / `start.command` 仍有可执行位。
3. **中文文件名**：条目名按 UTF-8 编码并置 UTF-8 标志（`flag_bits` 含 `0x800`）。上一版用系统 `zip -r` 打包时未置该标志，部分解压工具会把 `本机工作助手-v1.0.1/` 显示成 `µ£¼µ£║...`，本次一并修掉。

新增 `tools/check_release.py`，在打包前执行：

```bash
python tools/check_release.py --zip release/本机工作助手-v1.0.1.zip
```

断言：

- `start.bat`：ASCII-only、CRLF、无 BOM、无裸 LF/孤立 CR，包含 `@echo off`、`%~dp0`、`py -3`、`python3`、`pause`。
- `start.sh` / `start.command`：LF、无 CR、无 BOM、可执行。
- zip 内脚本再次校验换行与 `external_attr` 可执行位。
- zip 不含 `.venv/`、`data/`、`demo-workspace/`、`__pycache__/`。
- 必需 README、验收表、备份恢复、故障排查、已知限制、交付清单、Windows 修复说明均在包内。
- 解压后的 `app/` 可用当前 Python 通过 `compileall`。
- 当前环境若安装 wine，可加 `--wine` 做一次有界的 `cmd` 解析冒烟；本环境未安装 wine，已明确输出跳过原因。

当前结果：源脚本 3 项 + 包内 6 项，共 **9 项 PASS / 0 FAIL**（wine 项按要求跳过）。

## 6. 验证范围与限制

- 已在 Linux 干净目录解压最终 zip，执行 `start.sh` 完成首次依赖安装、启动、健康检查与自检。
- 已静态校验 `start.bat` 的 CRLF/ASCII/无 BOM/关键 token。
- 本环境没有 Windows 与 wine，**没有实际双击 Windows 的运行时验证**；这一点在交付说明中明确标注，不用静态检查冒充 Windows 实测。
- 建议用户在 Windows 上重新解压 1.0.1 包后双击 `start.bat`；若仍失败，保留窗口截图与完整输出，按 `docs/故障排查.md` 排查。

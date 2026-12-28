# P4 F lab · 构建安装与回环验收（packaging/p4_lab）

F 组的独立检查器、隔离探测驱动、安装矩阵与修复提案。**默认只读**：不安装、不升级、
不修复、不卸载、不改防火墙/注册表/服务/分页文件，不清理他人缓存或历史交付物。
所有输出只写到 `--out`（默认 `build/v35/p4/F/rNNN`，每次新建，不覆盖旧 run）。

## 文件

| 文件 | 作用 |
|---|---|
| `run.py` | 唯一入口：`inventory` / `verify-stage` / `probe` / `plan-install` / `matrix-plan` / `validate-events` / `new-run` |
| `_p4lab.py` | 公共库：P4.1 事件流、脱敏、证据目录、哈希、PE 解析（导入表/延迟导入/版本资源）、Authenticode 状态、内存/磁盘、进程与监听查询、Job 对象 |
| `inventory.py` | 只读环境与依赖盘点：Windows/x64/WebView2/Rust/MSVC/Python/Node/OpenCode/阶段指纹；缺失、版本不符、未验证三组；磁盘与提交余量预算；D 盘不足与 Windows 1455 的恢复步骤 |
| `verify_stage.py` | 对照冻结清单核验 stage：路径穿越、重解析点、重复文件、缺 DLL、未知来源、内嵌 UI、测试档/个人配置/密钥/调试端口、压缩包 CRC 与解压摘要；无清单只生成候选清单（禁止自证可信） |
| `probe.py` | 仅对已核验（或显式 `--allow-unverified` 诊断）的本地程序做隔离探测：Python socket / asyncio / WebSocket / OpenCode 健康与空会话 / 宿主协议；连接成功与应用层握手分栏 |
| `_ws_echo_server.py` | 用 stage 自带 Python 与其 `websockets` 包起的 127.0.0.1 动态端口回显服务（probe 的 WebSocket 层） |
| `plan_install.py` | 只生成安装计划：前置条件、计划命令、预期差异、回滚步骤、防火墙规则判定（纯函数）、卸载残留判定、E19/E20 矩阵 |
| `matrix.ps1` | 矩阵驱动：默认 `-Mode DryRun` 只读快照 + 调 `run.py matrix-plan`；`-Mode Execute` 需 `authorization.json`，本轮未授权且未执行 |
| `samples.jsonl` | P4.1 合法样例（7 行：4 条 ok，3 条非 ok：failed/timeout/blocked） |
| `invalid.jsonl` | 应被拒绝的样例（19 行，每行带 `reason` 说明拒绝原因） |

## 命令与退出码

从产品根目录 `D:\aivela\aivela` 运行：

```powershell
.venv\Scripts\python.exe -B packaging\p4_lab\run.py inventory --out OUT [--stage STAGE] [--requirements REQ.json] [--no-signature]
.venv\Scripts\python.exe -B packaging\p4_lab\run.py verify-stage --stage STAGE [--manifest MANIFEST] --out OUT
                                 [--archive ZIP] [--requirements REQ.json] [--ui-source DIR] [--strict]
.venv\Scripts\python.exe -B packaging\p4_lab\run.py probe --stage STAGE --case local-only --out OUT
                                 [--stage-diff stage-diff.json | --allow-unverified] [--work-root DIR] [--timeout 20] [--keep-work]
.venv\Scripts\python.exe -B packaging\p4_lab\run.py plan-install --stage STAGE --target DISPOSABLE_ROOT --out OUT [--stage-diff D] [--snapshot S]
.venv\Scripts\python.exe -B packaging\p4_lab\run.py matrix-plan --snapshot snapshot.json --stage STAGE --target-root DISPOSABLE_ROOT --out OUT
.venv\Scripts\python.exe -B packaging\p4_lab\run.py validate-events FILE.jsonl [--allow-skips]
powershell.exe -NoProfile -ExecutionPolicy Bypass -File packaging\p4_lab\matrix.ps1 -Stage STAGE -TargetRoot DISPOSABLE_ROOT -Out OUT [-Python PY]
```

`--run-id` 是全局参数（放在子命令前），默认每次生成新的 `f-<时间>-<hex>`；重启必须换 `run_id`。

| 退出码 | 含义 |
|---|---|
| 0 | 全部所需检查执行且通过（verify-stage 仅在冻结清单核验通过时；probe 仅在所有层执行且宿主也启动时——本轮不会发生） |
| 1 | 检查执行并失败（verify-stage 拒绝；probe 有失败层；validate-events 有非法行） |
| 2 | 被阻断 / 未验证 / 未授权 / 仅候选清单（verify-stage 无冻结清单；probe 有未运行层；plan-install 与 matrix-plan 未授权） |
| 3 | 用法错误（run.py 参数错误；matrix.ps1 的 Execute 门禁拒绝） |
| 4 | 工具内部错误 |

`probe` 拒绝在无 `--stage-diff`（`verdict=verified` 且路径一致）时启动任何进程；`--allow-unverified`
只用于诊断历史包，结果记为 `stage_verified=false`，不能作为候选包通过。

## 冻结清单格式（`aivela.p4-stage-manifest/1`）

主线评审后冻结并保存在 stage 之外；`verify-stage --manifest` 只接受这种文件：

```json
{
  "schema": "aivela.p4-stage-manifest/1",
  "frozen": true,
  "frozen_by": "mainline",
  "trust": "frozen",
  "files": [
    {"path": "Aivela.exe", "size": 7211520, "sha256": "<64 hex>", "source": "mainline build ...", "version": "0.2.0-dev-preview", "pe_version": "0.2.0.0"}
  ],
  "ui_pages": {
    "center.html": {"start": "<!doctype html>...", "length": 743416, "sha256": "<64 hex>"}
  }
}
```

- `path` 必须是 stage 内相对 POSIX 路径；绝对路径、`..`、`/`、盘符、非法字符一律拒绝；
  Windows 大小写折叠后的重复路径拒绝。
- `size`/`sha256`/`source` 必填（未知来源不接受）；`version` 可选，若给出则对 `.exe/.dll/.pyd`
  与 `*.dist-info` 做静态比对（PE 版本资源或 dist-info 名）；其他文件给出 `version` 时必须带
  `version_check` 说明如何核验，否则报 `VERSION_UNVERIFIABLE`。
- `ui_pages` 可选：用 `(start 标记, length, sha256)` 指定内嵌页面；缺省时对照本轮构建的
  `clients/windows-app/ui-next/dist/{center,floating,quick}.html` 与
  `clients/windows-app/ui/confirm.html` 的完整字节，未命中即 `UI_PAGE_NOT_EMBEDDED`。
- 候选清单（`candidate-manifest.json`）带 `trust=candidate_only_self_attested`、
  `candidate_only=true`、`frozen=false`，且所有 `source` 为 `UNCLASSIFIED: fill in before freezing`。
  `verify-stage` 即使面对被改成 `frozen=true` 的候选文件也以 `CANDIDATE_SELF_ATTEST` 拒绝：
  候选清单不能自证可信，必须由主线重新生成并冻结。

## 输出文件

| 命令 | 文件 |
|---|---|
| 所有命令 | `evidence.json`（命令、退出码、计数、级别、时间）、`evidence-<cmd>-<时间>.json`、`events.jsonl`（P4.1，本组仅 `install.checked` / `loopback.checked`） |
| inventory | `inventory.json`：`host`、`tools`、`stage`、`dependencies`、`groups{missing,version_mismatch,unverified}`、`budget{estimate,drives,problems,ok,recovery}`、`not_run` |
| verify-stage | `stage-diff.json`：`verdict`（verified/rejected/candidate_only）、`scan`、`dll`、`ui`、`archive`、`problems[]`（带 `code`）、`warnings[]`；无冻结清单时另写 `candidate-manifest.json` |
| probe | `probe.json`：`level`（L2）、`isolation`、`steps[]`（每步 `result/connect/handshake/listener_pid/address/elapsed_ms/detail/stop`）、`residual`、`work_cleanup`、`not_run`、`failed_steps` |
| plan-install | `install-plan.json`、`rollback.md` |
| matrix-plan / matrix.ps1 | `matrix.csv`（24 格）、`matrix.json`、`rollback.md`、`snapshot.json`（脱敏后的只读快照） |

关键拒绝码（`stage-diff.json.problems[].code`）：`STAGE_MISSING`、`MANIFEST_REFUSED`、
`CANDIDATE_SELF_ATTEST`、`NOT_FROZEN`、`DUPLICATE_PATH`、`MISSING_FILE`、`SIZE_MISMATCH`、
`HASH_MISMATCH`、`VERSION_MISMATCH`、`VERSION_UNVERIFIABLE`、`EXTRA_FILE`、`REQUIRED_FILE_MISSING`、
`REPARSE_POINT`、`UNREADABLE`、`DLL_MISSING`、`DLL_WRONG_LOCATION`、`ARCH_MISMATCH`、
`PE_UNREADABLE`、`UI_PAGE_NOT_EMBEDDED`、`UI_PAGE_HASH_MISMATCH`、`UI_TEST_ARTIFACT_EMBEDDED`、
`DEBUG_PORT_IN_UI`、`DEBUG_PORT_IN_BINARY`、`SECRET_IN_UI`、`SECRET_IN_STAGE`、`SECRET_IN_BINARY`、
`PERSONAL_CONFIG_IN_STAGE`、`TEST_ARTIFACT_IN_STAGE`、`ARCHIVE_TRAVERSAL`、`ARCHIVE_DUPLICATE_ENTRY`、
`ARCHIVE_CRC`、`ARCHIVE_HASH_MISMATCH`、`ARCHIVE_DIGEST_MISMATCH`、`ARCHIVE_FILE_NOT_IN_STAGE`、
`DEPENDENCY_MISSING`、`DEPENDENCY_VERSION_MISMATCH`。
软告警（`--strict` 时失败）：`DLL_NOT_APPLOCAL_MSVC`（只能从 System32 解析的 VC++ 运行库）、
`site-packages` 内的非 x64/`DLL_WRONG_LOCATION`（第三方包自带的多架构辅助程序）、`DEBUG_SYMBOL_IN_STAGE`。

## probe 隔离与边界

- 私有根目录建在 `--work-root`（默认 `%TEMP%`，C: 盘），含 `work/config/data/logs/tmp` 与私有
  `profile`；子进程环境是白名单（`PATH/PATHEXT/SYSTEMROOT/WINDIR/COMSPEC/LANG/LC_ALL/TERM`）
  加私有 `TEMP/TMP/USERPROFILE/HOME/HOMEDRIVE/HOMEPATH/APPDATA/LOCALAPPDATA/XDG_*`，不复制父进程
  其余变量；**绝不读写用户真实的 `%APPDATA%\Aivela`、`%LOCALAPPDATA%\Aivela`**。
- 所有监听绑定 `127.0.0.1` 动态端口；长驻子进程放入 `KILL_ON_JOB_CLOSE` 的 Job 对象；只停止
  本次创建的 PID；结束后查 `netstat` 与进程快照确认无残留；默认删除私有根目录。
- 分层：`python_socket`（`brain\python\python.exe` 自连+回显）、`python_asyncio`（事件循环初始化、
  asyncio 服务端/客户端 TCP 回显）、`python_websocket`（stage 自带 `websockets` 服务 + 标准库
  RFC 6455 客户端握手与回显）、`opencode`（`resources\opencode.exe serve`：`/global/health` 版本门禁
  1.19.6、创建空会话、`/session/status`、删除会话、停止与残留）、`host_protocol`（`freefall.cli serve`
  + `aivela.integration.production:hook`，宿主侧 HMAC 所有者证明、`runtime.ready` 控制端点
  `health`/`status`、退出码 15）。`native_host_launch`（`Aivela.exe` 可见窗口 + WebView2）**未运行**，
  永远列为 `not_run`，因此 probe 不会给出整体通过。
- 连接成功（TCP 建立）与应用层握手（正确应答）是两列；`--allow-unverified` 的诊断结果
  `level=L2`，不代表候选包通过。

## A/B 依赖清单接收格式（待办）

本轮未收到 A/B 提交的本地模型与 DLL 版本清单。接收文件为 JSON（数组或 `{"items": [...]}`），
每项必须含字符串 `name`、`version`、`kind`（`pip|model|dll|exe|file`），可选 `required_for`
（如 `"A"`/`"B"`）、`path`（相对 stage 或绝对路径）、`sha256`（`model`/`file` 强烈建议）：

```json
[
  {"name": "onnxruntime", "version": "1.22.0", "kind": "pip", "required_for": "A"},
  {"name": "sherpa-onnx", "version": "1.12.0", "kind": "pip", "required_for": "B"},
  {"name": "sensevoice-small.int8.onnx", "version": "1", "kind": "model", "path": "brain/models/sensevoice-small.int8.onnx", "sha256": "<64 hex>", "required_for": "B"}
]
```

用法：`inventory --stage STAGE --requirements REQ.json` 与 `verify-stage --stage STAGE --requirements REQ.json`。
分类结果进入 `missing` / `version_mismatch` / `unverified`（无 `sha256` 的 model/file 记 `unverified`
并记录实际摘要供主线冻结）。`pip` 在 stage 的 `brain/python/Lib/site-packages` 中按
`<name>-<version>.dist-info` 匹配；`dll`/`exe` 先查 stage 内 `path`，再查 System32 的 PE 版本资源。

## matrix.ps1 授权文件（本轮未授权，未执行）

`-Mode Execute` 需要 `-Authorization auth.json -Cell <cell> -ConfirmCell <cell>`，且 `auth.json` 满足：

```json
{
  "schema": "aivela.p4-authorization/1",
  "approval_id": "...", "approved_by": "...", "expires_at": "2026-12-29T00:00:00Z",
  "disposable_root": "C:\\p4-disposable",
  "approved_cells": ["Public-fixed-fresh-install"],
  "allow_loopback_uac": false
}
```

门禁还要求：`TargetRoot` 位于 `disposable_root` 下且不是默认安装目录/Program Files/Windows 目录；
观测到的网络类别等于格子的网络类型；`-Cell` 与 `-ConfirmCell` 一致；授权未过期。
即使满足，也只调用 stage 自带的 `Install-/Uninstall-/Loopback-Aivela.ps1`（`-Silent -NoShortcuts
-NoRegistry -NoLaunch`）；UAC 仅由官方脚本在 `repair-approved-fixed-dir` 且 `allow_loopback_uac=true`
时发起，不继承历史授权。此路径未在本轮实测。

规则判定（`plan_install.evaluate_rules`）只接受目标目录哈希组内的恰好两条规则：
`<group>-python`、`<group>-opencode`，程序分别精确等于 `<target>\brain\python\python.exe` 与
`<target>\resources\opencode.exe`，方向 Inbound、动作 Allow、配置仅 Public、已启用、协议 TCP、
本地与远端均仅 `127.0.0.1`、EdgeTraversalPolicy Block、防火墙 Public 配置开启。任何通配/Any、
共享 Python、WebView2、局域网段、额外/缺失规则、其他组规则、关闭防火墙均判 `conflict`。
卸载判定（`evaluate_uninstall`）检查本组规则无残留、其他组规则未丢失、目录与注册表项已清、
用户数据清单不变。

## 测试

```powershell
.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/p4_lab
.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/test_windows_msi_installer.py
$env:AIVELA_OPENCODE_BIN="$HOME\AppData\Local\Programs\Aivela-R1-Qualification\resources\opencode.exe"
.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/aivela/test_opencode_server.py::test_the_real_binary_starts_healthily_and_stops -rs
CARGO_BUILD_JOBS=4 bash /c/Users/%USER%/build-env.sh check --offline --locked --manifest-path clients/windows-app/Cargo.toml --target-dir C:/Users/%USER%/p4-target/F-check -j 4
```

`tests/p4_lab` 的夹具 stage 用真实系统 PE（`version.dll`、`whoami.exe`、项目 venv 的 `python.exe`
启动器 + `python312.dll` + `vcruntime140.dll`）与官方安装脚本组装；`brain` 是可用 venv 布局
（`pyvenv.cfg` + 单个 `.pth` import 行把项目 site-packages/src/pywin32 加入子进程），所以
socket/asyncio/websocket 层真实运行，`resources/opencode.exe` 是 `whoami.exe` 替身（启动即失败），
因此测试不依赖本机 OpenCode 或真实系统规则状态；`matrix.ps1` 测试只以 DryRun 与授权缺失的
Execute 拒绝路径运行，并在前后比对目标目录树，证明零写入。

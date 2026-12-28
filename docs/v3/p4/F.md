# V3.5 第四阶段 · F 组（release_lab）交付报告

2026-12-28 · Windows x64 · 产品仓 `D:\aivela\aivela` · 分支 `dev` · HEAD `535da4e`（工作树含主线未提交/未跟踪成果，全部在六组白名单之外）
共享仓 `D:\aivela\freefall-windows` · `dev` · HEAD `a0d3ecc`（只读）

**结论：模块通过（L1 单测全通过，L2 历史 R1 包的真实进程探测各层通过）；主线联调与发布实测未完成。**
本轮没有冻结的候选 stage，没有收到 A/B 依赖清单，没有安装/升级/修复/卸载授权，没有启动 `Aivela.exe` 原生宿主。
历史 R1 安装目录的只读诊断属 L2，不代表候选包通过。

## 1. 基线与现场

- 白名单目录启动时均不存在（`packaging/p4_lab`、`tests/p4_lab`、`docs/v3/p4` 无在制文件；`build/v35/p4/` 下仅主线 `main/`）。无阻塞冲突。
- 只读参考：`packaging/release/build_release.py`、`packaging/release/install/{Install-Aivela.ps1,Uninstall-Aivela.ps1,Loopback-Aivela.ps1,check_loopback.py}`（按当前工作树含主线未提交改动）、`tests/test_windows_msi_installer.py`、`tests/aivela/test_opencode_server.py`、`src/aivela/runtime/opencode/`、`src/freefall/server/__init__.py`、`src/aivela/integration/task_control.py`、`clients/windows-app/src/brain.rs`。未修改任何只读文件。
- 本机环境（r001 inventory）：Windows 10 Pro 26H2 build 26300 UBR 10251，x64，非管理员；WebView2 Runtime 148.0.3967.83；cargo/rustc 1.100.1；MSVC 14.44.35207；Windows SDK 10.0.26100.0；Node v24.15.0 / npm 11.12.1；项目 venv Python 3.12.10；系统 Python 3.12.10；网络类别 Public（WLAN）；防火墙 Domain/Private 关闭、Public 开启。
- 历史安装目录 `%LOCALAPPDATA%\Programs\Aivela-R1-Qualification`（V3.4-R1 内部构建，由 `D:\aivela\artifacts\Aivela-V3.4-R1-internal-win-x64.zip` 解压并静默安装；未修改、未删除）。
- 机器上现存 2 条持久回环规则，组 `Aivela-Loopback-CDCBC0759536770FB19EE87E`（由历史 R1 安装目录路径哈希得出）：`-python` 指向该目录 `brain\python\python.exe`，`-opencode` 指向 `resources\opencode.exe`；均为 Inbound/Allow/Public/Enabled/TCP/本地与远端 127.0.0.1/Edge Block。本轮只读观测，未新增、修改或删除任何规则；`HKCU\...\Uninstall\Aivela` 不存在。
- 磁盘：D: 可用由开工时约 12 GB 降至 6.5 GB（其他作业在写），C: 约 29 GB。所有 target/临时目录均在 C:。内存提交余量在 r001 时为 6.04 GiB（可用物理 0.74 GiB，负载 95%），有 1455 风险记录在 `inventory.json.budget.problems`。

## 2. 本组修改/新增路径（仅白名单）

新增（全部未跟踪，未 add/commit）：

- `D:\aivela\aivela\packaging\p4_lab\`：`run.py`、`inventory.py`、`verify_stage.py`、`probe.py`、`plan_install.py`、`_p4lab.py`、`_ws_echo_server.py`、`matrix.ps1`、`README.md`、`samples.jsonl`、`invalid.jsonl`
- `D:\aivela\aivela\tests\p4_lab\`：`__init__.py`、`conftest.py`、`test_events.py`、`test_inventory.py`、`test_verify_stage.py`、`test_probe.py`、`test_plan_install.py`
- `D:\aivela\aivela\docs\v3\p4\F.md`（本文件）
- `D:\aivela\aivela\build\v35\p4\F\r001` … `r012`（已 gitignore）

未改 `tests/` 父目录 `__init__.py`（不存在且未新增）、未改 `packaging/release/**`、`src/**`、共享仓或 CI。本组隔离 venv 未安装任何临时依赖（纯标准库 + 既有 pytest/pywin32；测试用项目 venv 的 `websockets`/`httpx` 只作为被测环境已有包）。

## 3. 接口摘要

CLI（`python -B packaging/p4_lab/run.py [--run-id ID] <cmd>`）：

| 子命令 | 参数 | 输出 | 退出码 |
|---|---|---|---|
| `inventory` | `--out OUT [--stage S] [--requirements R] [--no-signature]` | `inventory.json` | 0 无缺失/不符；2 有缺失/不符 |
| `verify-stage` | `--stage S --out OUT [--manifest M] [--archive Z] [--requirements R] [--ui-source DIR] [--strict]` | `stage-diff.json`（+ `candidate-manifest.json`） | 0 verified；1 rejected；2 candidate_only / 清单被拒 |
| `probe` | `--stage S --case local-only --out OUT [--stage-diff D \| --allow-unverified] [--work-root W] [--timeout T] [--keep-work]` | `probe.json` | 0 全部层通过且无未运行；1 有失败层；2 有未运行层（含 `native_host_launch`）或未验证被拒 |
| `plan-install` | `--stage S --target DISPOSABLE_ROOT --out OUT [--stage-diff D] [--snapshot S]` | `install-plan.json`、`rollback.md` | 0 planned；2 blocked |
| `matrix-plan` | `--snapshot S --stage S --target-root R --out OUT` | `matrix.csv`、`matrix.json`、`rollback.md`、`snapshot.json` | 2（本轮永不执行） |
| `validate-events` | `FILE.jsonl [--allow-skips]` | stdout JSON 摘要 | 0 全部合法；1 有非法行 |
| `new-run` | — | 打印 `build/v35/p4/F/rNNN` | 0 |

`matrix.ps1`：默认 `-Mode DryRun` 只读快照并调用 `matrix-plan`（退出 0）；`-Mode Execute` 无有效 `authorization.json`（`aivela.p4-authorization/1`）时退出 3 且不执行。清单格式、拒绝码、A/B 依赖清单接收格式、授权文件格式、输出字段见 `packaging/p4_lab/README.md`。

P4.1 事件：本组只发 `install.checked`、`loopback.checked`；每条 18 个必填字段齐全，`seq` 从 1 递增、`t_ns` 单调、`error_ns` 为 `time.monotonic` 分辨率（15,625,000 ns）或 null；`run_id` 每次运行新建（`f-r001-inventory` 等）；单生产者单文件单写者（`EventStream` 以锁文件防并发，非法事件拒绝写入）；主线决策事件（`local.blocked` 等）不发。`samples.jsonl` 7 行（4 ok + failed/timeout/blocked 各 1），`invalid.jsonl` 19 行（每行 `reason` 说明；重复 seq、重复 JSON 键、越界字段、缺字段、非法枚举、非单调 t_ns、F 事件命名空间外事件、凭据、非 JSON、截断行）。

## 4. 命令与结果（分母/通过/失败/跳过/退出码）

从 `D:\aivela\aivela` 执行：

```powershell
# 本组测试（含夹具真实子进程与 2 次历史 R1 包探测；最终 r013，r007 为同内容前一次）
.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/p4_lab
# 既有 MSI 安装器测试（r008）
.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/test_windows_msi_installer.py
# 真实 OpenCode 二进制（r009）
$env:AIVELA_OPENCODE_BIN="$HOME\AppData\Local\Programs\Aivela-R1-Qualification\resources\opencode.exe"
.venv\Scripts\python.exe -B -m pytest -p no:cacheprovider -o addopts="" -q tests/aivela/test_opencode_server.py::test_the_real_binary_starts_healthily_and_stops -rs
# 主线工作树只读编译检查（r010，经 build-env.sh；C: 可用 ≥ 10 GB）
CARGO_BUILD_JOBS=4 bash /c/Users/%USER%/build-env.sh check --offline --locked --manifest-path clients/windows-app/Cargo.toml --target-dir C:/Users/%USER%/p4-target/F-check -j 4
```

| 命令 | 分母 | 通过 | 失败 | 跳过 | 退出码 | 日志 |
|---|---|---|---|---|---|---|
| `pytest -q tests/p4_lab` | 100（events 27 / inventory 7 / verify_stage 27 / probe 10 / plan_install 29） | 100 | 0 | 0 | 0 | `build/v35/p4/F/r013/pytest.log`（187.84 s；同内容前一次为 r007 226.44 s；1 条 zipfile 重复名警告来自夹具） |
| `pytest -q tests/test_windows_msi_installer.py` | 15 | 15 | 0 | 0 | 0 | `build/v35/p4/F/r008/pytest.log`（12.61 s） |
| `pytest -q tests/aivela/test_opencode_server.py::test_the_real_binary_starts_healthily_and_stops -rs` | 1 | 1 | 0 | 0（`-rs` 无跳过项） | 0 | `build/v35/p4/F/r009/pytest.log`（4.47 s；OpenCode 1.19.6；`ses_` 会话创建；子进程退出非 STILL_ACTIVE） |
| `cargo check --offline --locked ... --target-dir C:/Users/%USER%/p4-target/F-check -j 4` | 1 次检查 | 0 错误（31 warnings，dev profile） | 0 | — | 0 | `build/v35/p4/F/r010/cargo-check.log`（1m52s；主线工作树只读编译通过） |
| `run.py validate-events samples.jsonl` | 7 行 | 7 | 0 | 0 | 0 | `build/v35/p4/F/r011/samples-validate.log` |
| `run.py validate-events invalid.jsonl` | 19 行 | 0（预期拒绝） | 19 | 0 | 1 | `build/v35/p4/F/r011/invalid-validate.log` |

复验协调者此前报告的 12 个失败已全部修复：`test_plan_install.py` 缺 `import sys`；`other_group_rules` 断言把同组 2 条规则当成 1 条（改为集合+计数）；`preconditions` 要求 `target==stage` 且文件存在才报 `TARGET_IS_STAGE`（改为路径相等即拒绝，并补真实目录夹具）；`matrix.csv` 布尔为 JSON `false` 而非 `False`；无参数运行 `matrix.ps1` 应为默认 DryRun（退出 0）而非 Execute 拒绝（参数化中去掉空参数，DryRun 由 dry-run 测试覆盖）。另外修复了 `inventory.check_requirements` 对缺失 model/file 条目 `continue` 跳过后未 `append` 的真实缺陷（缺失依赖会被静默丢弃），以及 `check_ui` 在 `mmap` 上用 `in` 判断字节串恒为 False 的缺陷（改用 `find`）。

## 5. 本机进程级检查登记

| 运行 | 启动内容 | 端口/地址 | 时长 | 退出与清理 |
|---|---|---|---|---|
| r004 probe（历史 R1 包，`--allow-unverified`，`level=L2`） | stage 自带 `brain\python\python.exe`（3.12.14）子进程 4 个；`resources\opencode.exe`（1.19.6）子进程 1 个；私有根 `%TEMP%\aivela-p4lab-5vtlsm9b`（C:），环境仅白名单 + 私有 APPDATA/LOCALAPPDATA/USERPROFILE/XDG_* | socket 127.0.0.1:4491（PID 23080，156 ms，exit 0）；asyncio 127.0.0.1:4495（PID 39476，266 ms，exit 0）；WebSocket 127.0.0.1:4505（PID 9748，531 ms，stdin 关闭后 exit 0）；宿主协议 127.0.0.1:4507 + 文档化控制通道 127.0.0.1:4529（PID 33440，5.5 s，stdin 关闭 exit 15）；OpenCode 127.0.0.1:6108（PID 6756，2.5 s，terminate 后 exit 1） | 合计约 9 s | 各步 `stop.alive_after=false`；`residual.clean=true`（无 stage 进程、无残留监听）；私有根已删除；控制通道端口由私有 profile 的 `.freefall/control-<ws端口>.json` 文档化，无未记录监听 |
| r009 真实二进制测试 | `OpenCodeServer` 启动历史 R1 `resources\opencode.exe`（独立 `tmp_path` work/config/data，127.0.0.1 动态端口，随机密码经环境变量） | 127.0.0.1 动态端口（测试内部） | 4.47 s（含 pytest 开销） | 1 passed；测试断言子进程退出码非 259；事后进程快照无 `Aivela.exe`/`opencode.exe`（`r009/residual-after.json`） |
| r013（及 r007）`pytest tests/p4_lab` | `test_probe.py` 内：夹具 stage 的 venv Python 子进程（socket/asyncio/websockets 回显服务 + 工作树 brain）；2 次历史 R1 包实时探测（各含上述 5 步，共 2 个 OpenCode 进程）；`test_plan_install.py` 的 `matrix.ps1` DryRun 只读快照（PowerShell 隐藏子进程） | 均为 127.0.0.1 动态端口 | r013 187.84 s / r007 226.44 s 总时长 | 100 passed；每次探测后 residual 断言为 clean、私有根删除；矩阵测试前后目标目录树一致 |
| r010 cargo check | 无本组常驻进程；cargo/rustc/link 在 C: target 编译 | — | 1m52s | exit 0，无残留构建进程 |

- 隔离确认：子进程 `APPDATA`/`LOCALAPPDATA`/`USERPROFILE`/`HOME`/`TEMP`/`TMP`/`XDG_*` 全部指向私有根，父进程仅传 `PATH/PATHEXT/SYSTEMROOT/WINDIR/COMSPEC/LANG/LC_ALL/TERM`；**未读写用户真实的 `%APPDATA%\Aivela` 与 `%LOCALAPPDATA%\Aivela`**；模型凭据只用占位符 `offline-fixture-not-a-credential`（经 `FREEFALL_APP_KEYS`/`DEEPSEEK_API_KEY` 仅传给子进程，不落盘、不进 argv/日志）；未发送任何模型请求（`runtime.ready` 在 OpenCode 健康后到达即停，probe 空会话无 prompt）。
- 无授权未运行：未启动 `Aivela.exe`（会弹可见窗口与 WebView2）、未运行 `Install-/Uninstall-/Loopback-Aivela.ps1`、未请求 UAC、未改防火墙/注册表/服务/分页文件。
- 事后全机快照：`Aivela.exe`/`opencode.exe` 进程 0 个；无来自本组 PID 的监听；本组 `%TEMP%\p4lab-*`、`aivela-p4lab-*` 目录 0 个。

## 6. 历史包盘点结论（只读，L2 诊断，不代表候选包通过）

- 版本与来源：`0.2.0-dev-preview`（V3.3-R1 依赖 + V3.4 内部构建，`.aivela-installed` 与 `VERSION.txt` 首行一致；`V3.3-INTERNAL.txt`/`V3.4-INTERNAL.txt` 声明未签名、内部验收）。来源压缩包 `Aivela-V3.4-R1-internal-win-x64.zip`：SHA-256 `324334c29af8d2f57fed1e1b43e9b582503d6433e8db0883c209639f38fc9e87`，与 `.sha256` 旁路一致；7101 条目全部 CRC 通过，无重复/穿越/符号链接条目，解压后逐文件摘要与压缩包一致，顶层目录 `Aivela-win-x64`（r003）。
- 关键摘要（r001/r002）：`Aivela.exe` `ba6f505c523f8a21a79b77aeb86ce13038f07ee6b61d5361c65cf295526e8abb`（NotSigned）；`resources/opencode.exe` `9a735720499bfaed8fc62db6f45123aebff929f33af885038068e8068da51cf5`（Valid，Anomaly Innovations；PE FixedFileVersion 1.4.4 为 Bun 编译器版本，运行期 `/global/health` 为 1.19.6）；`WebView2Loader.dll` `86545b66...`（Valid，Microsoft）；`brain/python/python.exe` `4eb51b7d...`、`python312.dll` `199e1a63...`（NotSigned，Python 3.12.14）；`vcruntime140(_1).dll` Valid（Microsoft Windows）；安装/卸载/回环脚本与当前工作树字节一致（`44a482fe...`、`9b214d49...`、`5589e030...`、`check_loopback.py` `468fd0ef...`）。
- inventory 分组：缺失 0；版本不符 0；未验证 3（代码签名——无证书；A/B 依赖清单未收到；`resources/opencode.exe` 静态 PE 版本不能代表运行期版本，需 probe）。
- verify-stage（r002，无冻结清单→仅候选清单，退出 2）：扫描 7103 个文件/686,708,523 字节（排除 119 个 `__pycache__`/日志类），PE 185 个（x64 181、x86 2、arm64 2，后两者为 site-packages 内 pip distlib 多架构占位 exe，软告警）；**拒绝项 5 个**：
  1. `DLL_WRONG_LOCATION` ×2：`Aivela.exe` 导入 `VCRUNTIME140.dll`、`VCRUNTIME140_1.dll`，stage 中只在 `brain\python\` 下，不在 exe 加载搜索路径；在无 VC++ Redistributable 的干净机器上无法启动。
  2. `UI_PAGE_NOT_EMBEDDED` ×3：`center.html`/`floating.html`/`quick.html` 与本轮 `clients/windows-app/ui-next/dist` 构建不一致（旧版页面）；`confirm.html` 与本轮 `clients/windows-app/ui/confirm.html` 一致。内嵌 HTML 共 7 段，无调试端口、无测试页 `preview.html`、无凭据、无个人路径。
  - 软告警 13：`DLL_NOT_APPLOCAL_MSVC` 7（win32comext mapi、pyclipper、onnxruntime 仅能从 System32 解析 MSVCP140）；site-packages 内跨目录 `.pyd` 1；非 x64 占位 exe 4；未给依赖清单 1。stage 内无测试档、个人配置、密钥；未发现重解析点。
- 候选清单：`r002/candidate-manifest.json`（`trust=candidate_only_self_attested`、`frozen=false`、`source` 全部为 `UNCLASSIFIED: fill in before freezing`），不得作为信任锚；`verify-stage --manifest` 对候选或非主线冻结文件一律拒绝（`CANDIDATE_SELF_ATTEST`/`NOT_FROZEN`）。
- probe（r004）：5 层全部 `connect=ok`、`handshake=ok`；OpenCode `/global/health` 200、`version=1.19.6`、创建空会话（`ses_`）、`/session/status` 空闲；宿主协议所有者 HMAC 证明通过、`runtime.ready` 控制端点 `health`/`status` 均 `ok`、队列空；`native_host_launch` 未运行；整体 `verdict=partial`、退出 2。
- 结论：历史包可作 L2 诊断与真实二进制来源，但不是候选包，未通过本轮静态验收；缺陷（Aivela.exe 的 VC 运行库位置、内嵌 UI 版本）已列入修复提案。

## 7. 安装矩阵与 plan-install（只读 dry-run，未执行）

- `matrix.ps1 -Mode DryRun`（r005，退出 0）：读系统快照（规则 2 条/1 组、防火墙配置、网络 Public、进程、卸载键、目标目录），生成 24 格 `matrix.csv`（Public/Private × portable/fixed × fresh-install/upgrade-in-place/reinstall-duplicate/repair-refused/repair-approved-fixed-dir/uninstall-and-conflict）：22 格 `blocked_precondition`（18 格 `NO_EXISTING_INSTALL`，4 格 `STAGE_UNVERIFIED`），2 格 `not_applicable`（portable 的 repair-approved 仅固定目录适用）；`executed=false` 全部；60 条事件（22 install.checked blocked + 12 loopback.checked blocked）；`rollback.md` 含每格最小回滚步骤；临时快照文件已删除，目标目录零写入。
- `plan-install`（r012，修复后重跑；退出 2）：`status=blocked`、`reasons=[STAGE_UNVERIFIED]`、`executed=false`、`authorization=not_granted`、`writes_outside_out=[]`；目标目录 `%TEMP%\p4lab-disposable\plan-target\Aivela` 保持为空；目标哈希组 `Aivela-Loopback-0FB0A63C3FA0802A90346D3E` 规则 `missing`；观测到其他组 `Aivela-Loopback-CDCBC0759536770FB19EE87E`（历史 R1）未被触碰；`rollback.md` 给出操作者步骤（本组不自行删除规则/目录/注册表）。r006 为修复 `other_groups` 重复前的首次记录，结论相同。
- 规则/卸载判定由纯函数覆盖：恰好两条必要规则通过；通配程序、共享 Python、WebView2、Any/局域网地址、非 Public、禁用、Outbound、Block、UDP、Edge Allow、缺失/额外规则、关闭防火墙全部判 `conflict`；卸载检查本组残留、误删其他组、目录/注册表残留、用户数据变化。
- 授权门禁测试：`matrix.ps1` 无参数/`-Mode Execute` 无授权/缺 `-ConfirmCell`/过期授权均退出 3 且目标目录树前后一致；从未进入真实执行分支。

## 8. 验收分级（模块 / 主线联调 / 发布实测）

| 级别 | 模块验收 | 主线联调 | 发布实测 |
|---|---|---|---|
| L1（回放/单测/故障注入） | **通过**：`tests/p4_lab` 100/100；`test_windows_msi_installer.py` 15/15；负例覆盖缺文件、错哈希、错尺寸、错版本、额外文件、路径穿越、重复清单条目、重解析点、缺 DLL/错位置、测试页/调试端口/密钥/测试档/个人配置、压缩包 CRC/摘要/重复/穿越/旁路不符、规则冲突、卸载残留、服务启动超时、非预期监听、零写入、候选清单不自证可信、P4.1 合法/非法事件 | 未运行：候选 stage 与冻结清单未由主线提供；A/B 依赖清单未收到 | 未运行 |
| L2（真实进程/可替换依赖） | **历史 R1 包诊断通过**：probe 5 层（Python socket/asyncio/WebSocket/OpenCode 1.19.6 健康+空会话/宿主协议所有者握手与控制通道）全部 connect+handshake ok，无残留；真实 `opencode.exe` 启动/健康/会话/停止用例 1 passed（非 skipped）；夹具 stage 的 Python 层真实运行 | 未运行：probe 需要 `stage-diff.verdict=verified`（冻结清单）；正式包需重新验证身份、标准账户启动、升级、卸载 | 未运行 |
| L3（生产模型/原生宿主/真实应用） | 未运行：无模型凭据（仅服务层测试），未启动 `Aivela.exe` 原生宿主；双仓新新/新旧/旧新/旧旧矩阵仅交付驱动与握手检查（`host_protocol` 层 + WebSocket 客户端），未运行四组合（需旧/新宿主与后端构建） | 未运行 | 未运行 |
| L4（安装包/真人/物理设备） | — | — | 未运行：安装/升级/修复/卸载/防火墙规则需一次性测试机与用户授权；Public/Private × 便携/固定 24 格全部未执行；签名缺失；无真人、麦克风与物理设备测试 |

按最弱环节计：本组**模块验收 L2（仅历史包诊断，候选包未验收）**；**主线联调未通过/未开始**；**发布实测未开始**。

## 9. 修复提案与主线待办

1. **候选 stage 构建**：把 `VCRUNTIME140.dll`、`VCRUNTIME140_1.dll` 放到 `Aivela.exe` 同目录（app-local）或在安装器中检测/安装 VC++ Redistributable；当前 `Aivela.exe` 只在 `brain\python` 下找得到它们。
2. **内嵌 UI**：用本轮 `ui-next/dist` 重新构建宿主，使 `center.html`/`floating.html`/`quick.html` 与本轮产物字节一致；`preview.html` 不入包。构建后给出四页摘要。
3. **冻结清单**：主线按 `README.md` 的 `aivela.p4-stage-manifest/1` 生成 `frozen=true, frozen_by=mainline` 的清单（含每文件 `source`、PE `version`/`pe_version`、`ui_pages` 的 start/length/sha256），保存在 stage 之外，再运行 `verify-stage --manifest` 与 `probe --stage-diff`。
4. **A/B 依赖清单**：按 README 的 JSON 格式提交本地模型与 DLL/pip 版本（`name/version/kind/path/sha256/required_for`）；当前两处 CLI 已支持，仅缺输入。
5. **安装与回环（E20）**：候选包在干净普通账户机器上按矩阵执行前，需先批准 `matrix.ps1 -Mode Execute` 的 `authorization.json`；重点验证无规则首次启动失败层（Public 下仅 127.0.0.1 的两条规则是否足够）、拒绝修复的可理解退出、升级保留旧设置、卸载按目录哈希只删本组规则。现存的 2 条历史 R1 规则归属 `Aivela-R1-Qualification`，主线评审是否保留或由操作者清理；本组未动。
6. **签名与身份**：正式包需 Authenticode 签名；`opencode.exe` 当前由 Anomaly Innovations 签名（Valid），`Aivela.exe`/`python*.dll` 未签名；主线需决定受信摘要/签名策略。
7. **双仓兼容（E19）**：交付了矩阵与握手检查驱动（`probe.py` 的 `host_protocol`、标准库 WebSocket 客户端），四组合（两仓新新/新旧/旧新/旧旧）需旧版二进制后运行；旧端缺能力安全关闭与“独立 Freefall 不声明 Aivela 绑定写入”未测。
8. **小项**：`packaging/release/build_release.py` 只打包不验 stage，建议打包前调用 `verify-stage`；`matrix.ps1` Execute 路径本轮未实测，首次启用需 dry-run 对照并保留 `rollback.md`。

## 10. 脱敏证据与资源清理

- 证据目录：`D:\aivela\aivela\build\v35\p4\F\`
  - `r001/` inventory（历史 R1 只读盘点：`inventory.json`、`events.jsonl`、`evidence*.json`、`stdout.log`）
  - `r002/` verify-stage（历史安装目录候选清单：`stage-diff.json`、`candidate-manifest.json`）
  - `r003/` verify-stage（V3.4-R1 zip 解压 + `--archive`：CRC/摘要/旁路）
  - `r004/` probe（历史 R1 各层：`probe.json`）
  - `r005/` matrix.ps1 DryRun（`matrix.csv`、`matrix.json`、`rollback.md`、`snapshot.json`）
  - `r006/`、`r012/` plan-install（`install-plan.json`、`rollback.md`）
  - `r007/`、`r013/`、`r008/`、`r009/` pytest 日志与 `evidence.json`（`r009/residual-after.json`）
  - `r010/` `cargo-check.log` 与 `evidence.json`
  - `r011/` `samples.jsonl`、`invalid.jsonl` 及其 `validate-events` 日志
- 脱敏：所有输出经 `scrub`/`scrub_tree`（用户名→`%USER%`，路径→`%LOCALAPPDATA%`/`%TEMP%`/`%USERPROFILE%`，密钥形态→`<redacted>`）；网络 SSID 不记录（仅接口别名与类别）；grep 核对 r001–r013 无真实用户名、无 SSID。
- 资源清理：本组临时目录（`%TEMP%\p4lab-*`、`aivela-p4lab-*`、解压目录）全部删除；r003 解压目录已删除；无本组进程/监听残留；未触碰他人缓存、历史安装目录、主线 `build/v35/p4/main/`。C: 保留 `C:\Users\%USER%\p4-target\F-check`（321 MB，本组 cargo check 目标目录，供主线复验加速；如不需要可整体删除）。

## 11. 最小回滚

1. 本组未安装、未升级、未修改任何系统状态（无规则/注册表/服务/分页文件/系统目录变更），无需系统回滚。
2. 代码回滚：删除未跟踪的 `packaging/p4_lab/`、`tests/p4_lab/`、`docs/v3/p4/F.md`（无提交，无需 `git revert`）。
3. 证据回滚：删除 `build/v35/p4/F/`（已 gitignore）；`C:\Users\%USER%\p4-target\F-check` 可按需删除。
4. 若未来按授权执行了 `matrix.ps1 -Mode Execute`，按对应运行目录 `rollback.md`：仅停止目标目录内进程（核对路径后按 PID）、仅移除目标哈希组 `Aivela-Loopback-<id>` 的两条规则（`Remove-NetFirewallRule -PolicyStore PersistentStore -Group ...`）、运行 `Uninstall-Aivela.ps1 -Silent -NoRegistry -InstallDir <target>` 或删除一次性目录、复跑 `matrix.ps1 -Mode DryRun` 核对该组消失且其他组与用户数据不变。

## 12. 交付前核对

- `git diff --check -- packaging/p4_lab tests/p4_lab docs/v3/p4`：退出 0（无输出）。
- `git status --short -- packaging/p4_lab tests/p4_lab docs/v3/p4`：仅 `?? docs/v3/p4/`（含其他组的 A.md/B.md/COORDINATION.md 与本组 F.md）、`?? packaging/p4_lab/`、`?? tests/p4_lab/`；本组无已跟踪文件改动、无暂存、无提交。
- 两仓 HEAD/分支未变：产品仓 `535da4e` `dev`；共享仓 `a0d3ecc` `dev`。

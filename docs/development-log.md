# 开发过程记录

## 背景

Quick User Switcher 的目标是在 Decky 快速访问菜单和游戏页面中简化 Steam 已保存账号之间的切换，同时处理离线模式，并尽量避免用户手动执行网络操作、重启进程或在多个界面之间来回跳转。

早期实现依赖了较多外部进程和 Steam 配置文件细节，例如：

- 修改 `loginusers.vdf` 或相关离线标记；
- 通过 `steam -shutdown`、进程信号和重新启动 Steam 可执行文件完成切换；
- 从 `steamwebhelper` 等进程的命令行参数推断登录状态；
- 在切换失败时自动切回原账号。

这些方案可以在某些版本或环境下工作，但副作用大、对 Steam 更新敏感，也在游戏模式和外部启动器场景下引发了新的问题。1.4.7 和 1.4.8 的目标是把切换流程收敛到 Steam 客户端公开的用户操作接口，并把高风险动作降级为“停止后续操作”而不是自动回滚。

## 版本节点

以下版本节点和提交对应当前 `feature/offline-switch` 分支中的开发历史。

### 1.4.0：两阶段在线/离线切换与自动回滚

- 提交：`c181fe2`（`fix: safe two-phase offline switching with automatic rollback`）
- 思路：先请求目标账号在线登录，确认登录后再以离线模式重新启动 Steam；失败时尝试恢复原账号。
- 问题：登录确认依赖解析 Steam 进程参数，无法可靠判断真实登录状态；失败时自动回滚会引入额外重启和状态切换风险。

### 1.4.2：进程重启流程的边界问题

- 提交：`26c0481`
- 现场日志显示 `steamwebhelper` 进程的 `--steamid=` 参数可能长期为 `0`，导致插件误判登录超时，流程停在等待阶段，或者在异常时触发恢复操作。
- 在 Bazzite 的 Gamescope 游戏会话中，如果前台 Steam 进程异常退出，会话脚本可能结束 Gamescope，导致退出游戏模式或回落到桌面。直接结束 Steam 进程的方案不可靠。

### 1.4.3–1.4.6：被否决的折中方案

为了让流程“看起来可控”，曾经尝试过隐藏按钮、要求用户手动再次选账号、要求用户手动切换到离线模式，或要求先断开网络再使用原生账号选择界面。这些方案没有解决自动切换需求，也违背了“系统保持联网、从插件内直接选目标账号”的目标，已被明确放弃并从当前实现中移除。

### 1.4.7：改用 Steam 客户端用户操作接口

- 提交：`10b51a4`（`fix: confirm Steam state for automatic offline switching`）
- 主要改动：
  - 删除基于 `steamwebhelper` 命令行参数的登录判断，也不再通过进程参数、日志或 `steam://changeuser` 跳转原生选择页。
  - 前端只读取 Steam 运行时的真实状态：`window.App` 是否已有当前用户、`GetServicesInitialized()` 是否完成、`m_CurrentUser.strSteamID` 是否为合法的 17 位 SteamID，以及 `m_CurrentUser.bIsOfflineMode` 是否为布尔值。
  - 使用 `SteamClient.User.RestartAsUser(accountName)` 发起切号，账号名来自后端读取的 `loginusers.vdf` 原始 `AccountName`，保留空格和大小写，不在前端重新拼接。
  - 当目标账号已登录且尚未离线时，最多调用一次 `SteamClient.User.GoOffline()`；目标本就离线时跳过。
  - Switch & Play 只有在目标账号和请求模式均确认，且确认没有游戏运行后才调用一次 `SteamClient.Apps.RunGame(...)`。
  - 后端只保存一条短期内存请求，按阶段推进并防止重复调用；过期、账号不匹配、取消或 Decky 后端重启都会取消后续动作，不自动切回、不重启 Steam、不改写 VDF。
  - 移除网络操作、强制结束进程和自动回滚逻辑；网络保持联网。
  - 面板提供“切换后自动进入离线模式”开关，并明确提示目标账号可能先上线。
  - 引入 `src/switch.tsx` 和 Node 模拟测试，重写 Python 后端测试。

### 1.4.8：游戏运行中阻止触发重启

- 提交：`16f8e1a`（`fix: refuse switching while a game or Wine runtime is running`）
- 现场现象：在游戏模式下切号时，画面停在 Steam 重启界面，只能长按电源键硬重启。
- 日志证据：
  - 两次点击时后台都已经有 Proton/Wine 进程在运行，日志中出现 `ProtonFixes`、`explorer.exe`、`d3ddriverquery64.exe`、`xalia.exe` 以及 `compatdata/0` 相关处理。
  - 点击切号后立即出现 Steam `Shutdown`，随后是 `ReexecSteamLinux: received re-exec request with code: -3 steamrt: 1` 和 `ReexecSteamLinux: sending host environment restart request`。
  - 之后日志没有出现新的 Steam 启动记录，画面因此停在重启界面。
- 根因：
  - 插件原先是调用 Steam 原生的 `RestartAsUser`，在游戏或 Proton/Wine 运行时 Steam 的退出流程可能停在重新启动前，宿主进程没有再次拉起 Steam。
  - 前端只检查了 Steam UI 的 `Router.RunningApps` / `MainRunningApp`，对于外部启动器或者未出现在 Steam 运行列表中的 Proton/Wine 游戏会漏检。
- 修复：
  - 后端 `prepare_switch` 在创建请求前扫描 `/proc`，检查属于 Steam 用户的进程。
  - 发现以下任一情况时拒绝准备切换：`wine*` 进程、`*.exe` Windows 进程，或命令行包含 `/steamapps/common/`、`/compatdata/`、`/steamapps/proton` 的游戏运行时进程。
  - 扫描失败或无法确定 Steam 用户时按“存在运行中游戏”处理，采用 fail-closed 策略；前端显示明确提示，不调用 `RestartAsUser`。
  - 不结束游戏进程，不重启 Steam，也不修改任何配置；需要用户自行完全退出游戏并等待 Steam 收尾。

## 当前实现结构

### `main.py`（Decky 后端）

- `get_users()` / `get_current_user()`：以只读方式解析 `loginusers.vdf` 的账号列表和最近使用账号，用于面板展示与目标账号名校验。
- `get_game_owner()` / `get_local_owners()`：读取游戏清单和本地配置中的归属/游玩信息，供游戏页显示提示。
- `_running_game_processes()` / `_running_games()`：读取 `/proc` 中 Steam 用户的进程名和命令行，识别 Wine/Proton 与游戏目录进程。
- `pending_switch()`：返回当前内存请求；过期时记录日志并清除。
- `prepare_switch()`：校验参数、目标账号、离线设置、是否已有请求以及是否仍有游戏运行，成功后生成一次性的切换请求（登录阶段 120 秒有效）。
- `cancel_switch()`：只取消后续动作，不执行回滚。
- `advance_switch()`：在一个事件循环回合内比较请求并推进状态，防止多个前端重放同一阶段：
  - 目标账号已登录且需要离线：把阶段推进为 `offline`（60 秒有效），返回一次 `offline` 授权；
  - 目标账号和请求模式一致：消费请求并返回一次 `finish` 授权；
  - 阶段、账号或状态不匹配：取消或返回空。

后端不保存账号密码，不读写登录凭据，不启动子进程，不向 Steam 配置文件写入切换标记。

### `src/switch.tsx`（前端切换控制）

- 通过 `currentPlayer()` 读取当前登录用户与模式；信息不完整时返回 `null`，不猜测状态。
- `selectable()` 检查 `window.loginStore.secureComputer` 以及 Steam 自身的登录账号列表中是否包含目标账号。
- `idle()` 检查 Steam UI 的运行应用状态；后端还会用进程扫描作二次防护。
- `switchUser()`：
  1. 校验当前用户、没有运行游戏、Steam 接口可用；
  2. 调用后端 `prepare_switch()`；
  3. 再次确认状态未变化，关闭侧边菜单；
  4. 调用一次 `SteamClient.User.RestartAsUser(accountName)`；
  5. 启动 `watchSwitch()` 后续状态机。
- `watchSwitch()` / `resume()`：
  - Decky UI 重载后自动恢复对后端请求的观察；
  - 每秒读取一次请求，连续两次采样确认目标账号与模式；
  - 调用 `advance_switch()` 推进阶段；
  - 收到 `offline` 时调用一次 `GoOffline()`；
  - 收到 `finish` 且是 Switch & Play 请求时，再次检查账号、模式和空闲状态后调用一次 `RunGame()`；
  - 任何异常或取消都只停止后续动作，不尝试回滚。仅对无副作用的 `pending_switch` 查询做有限次数重试，避免 UI 重连时误重发 Steam 动作。

### `src/index.tsx`（Decky UI）

- 快速访问面板和游戏页面的账号状态展示、切换确认、取消后续操作按钮。
- 配置项：
  - `show_switch_confirmation`：普通切号前是否显示确认框；
  - `switch_offline`：是否在切换后自动请求离线模式，默认开启。
- 类名与说明文字明确告知自动离线切换可能让目标账号先在线登录。
- 保留许可/归属提示和页面注入逻辑，不改变 Steam 的启动参数或账号选择偏好。

## 测试与验证

### 后端测试

```bash
python3 -B -m unittest -v test_switch_logs.py
```

覆盖：

- 面板切号也请求离线模式；
- 目标已离线时跳过第二次模式切换；
- 关闭自动离线时只接受在线模式；
- 登录/离线阶段过期后不恢复账号；
- 两个前端并发调用不能重复推进同一阶段；
- 目标账号错误、取消、后端重载；
- 运行中的 Wine/外部游戏进程阻止准备切换；
- 进程扫描只识别目标用户的游戏运行时，不误判空闲 Steam 进程；
- 非法输入、账号名保持原始值。

### 前端模拟测试

```bash
node --test test_switch.cjs
```

使用模拟 Steam 运行时和模拟 RPC 覆盖：

- 10 秒、19 秒、65 秒后才完成登录的场景，验证不依赖固定短超时；
- 两个阶段的 UI 重载与自动续接；
- 并发点击只执行一次切号、一次离线请求、一次游戏启动；
- Steam 接口缺失、账号不可选、安全计算机条件不满足、已有请求、运行游戏等拒绝场景；
- 取消、账号变化、模式变化、RPC 竞态及只读查询暂时失败；
- 任何失败场景不自动回滚、不重发游戏启动。

### 构建与类型检查

```bash
./node_modules/.bin/tsc --noEmit --skipLibCheck
./node_modules/.bin/rollup -c
```

Rollup 构建通过。类型检查使用 `--skipLibCheck` 跳过上游依赖声明中既有的 JSX 类型问题。

### 验证边界

以上测试均为单元测试或模拟测试，**没有在测试中真正切换真实 Steam 账号或启动真实游戏**。自动离线切换仍需在 Steam 游戏模式和桌面模式中分别进行真实场景回归验证。已确认的日志与故障只用于解释问题，不应被当作真实切号成功的证明。

## 已知限制与待验证事项

- 目标账号在自动离线流程中仍可能先在线登录；插件不提供“绝不联网”的保证。
- 如果 Steam 客户端更新移除或改变 `RestartAsUser`、`GoOffline`、`RunGame` 等接口，切换可能被拒绝。
- 运行中保护目前覆盖 Steam UI 运行状态和 `/proc` 中可识别的 Wine/Proton、Steam 游戏目录进程；非 Steam 启动且不在这些特征范围内的原生程序可能无法识别。
- Steam 在游戏运行时重启可能挂起，因此“退出游戏后再切号”是当前设计约束，而不是可绕过的限制。
- 桌面模式下的切换流程与游戏模式下的实际离线切换仍需要单独验证；不要依据本记录的模拟测试结果宣称所有实机场景已经修复。

## 排查时使用的日志信号

排查只读检查了用户授权的本机日志，不包含凭据信息：

- Decky：`Quick User Switcher loaded`、`Loaded Quick User Switcher (vX.Y.Z)`、`Switch prepared`、`Target login confirmed`。
- Steam Linux 启动日志：`ReexecSteamLinux`、`ReexecSteamLinux: sending host environment restart request`、`Shutdown`。
- Proton/Wine 进程日志：`ProtonFixes`、`compatdata`、`wineserver` 等。
- 判断修复是否真正加载，应核对 Decky 重启后的实际加载版本，而不是仅查看磁盘上的文件版本。

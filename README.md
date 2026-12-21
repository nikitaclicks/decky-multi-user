# Quick User Switcher（快速账号切换器）

一个用于 Steam Deck / SteamOS / Bazzite 的 [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) 插件，用于简化已保存 Steam 账号之间的切换，并支持切换完成后自动进入离线模式以及“切换并启动游戏”。

## 功能

- **在插件内直接切换账号**：选择已保存账号后，由 Steam 自己处理登录流程、PIN、家长控制、离线资格和游戏许可。插件不读取密码、令牌或会话，不修改 Steam 配置文件，也不跳转到原生的“选择账号”页面。
- **自动离线模式（默认开启）**：系统保持联网。插件确认目标账号登录且 Steam 服务就绪后，请求 Steam 进入离线模式。**这不是仅离线认证**：目标账号可能先在线登录，再切换到离线模式；如果切换失败，账号可能保持在线。
- **Switch & Play（切换并启动）**：在游戏页面等待目标账号及请求的模式都确认后，确认没有其他游戏运行才启动一次游戏。
- **运行中保护**：检测到游戏或 Wine/Proton 进程（包括 Steam 界面列表之外启动的游戏）仍在运行时，拒绝切号并给出提示，避免 Steam 在游戏运行期间重启而卡死。请先完全退出游戏，并等待 Steam 和服务加载完成。
- **可控的后续动作**：切换请求只保存在 Decky 后端内存中，可在插件面板取消后续离线和游戏启动；Steam UI 重载后会自动续接。请求超时、账号变化或状态异常时只取消后续步骤，**不会自动切回原账号、不会强制结束 Steam 进程，也不会自动重试**。
- **不改变偏好设置**：不修改 Steam 的启动参数、账号选择器偏好、网络连接或其他 Steam 设置。

## 截图

| Quick Access Menu | 游戏库页面 |
|:-----------------:|:----------:|
| ![插件面板](images/plugin-screen.png) | ![游戏页面](images/game-screen.png) |

## 安装

### 从 Decky 插件商店安装（推荐）

1. 在 Steam Deck 上打开快速访问菜单（QAM）
2. 切换到 Decky Loader 插件标签页（插头图标）
3. 打开插件商店
4. 搜索 “Quick User Switcher” 并安装

### 手动安装

1. 从 [Releases](https://github.com/nikitaclicks/decky-multi-user/releases) 下载最新版本
2. 解压到 `~/homebrew/plugins/`
3. 重启 Decky Loader

## 使用说明

### 普通切号

1. 打开快速访问菜单中的 Quick User Switcher。
2. 在账号列表中选择目标账号并确认。
3. 目标账号登录且 Steam 服务就绪后，若开启了自动离线模式，插件会请求 Steam 进入离线模式。
4. 切换过程中可随时在面板中取消后续离线和游戏启动。

“普通切号前确认”开关控制是否显示普通切号确认框。开启自动离线模式时，切号前仍会提示目标账号可能先上线的副作用。

### Switch & Play

在游戏库中打开游戏页面，如果该游戏由其他本地账号拥有或游玩过，会出现切换按钮。确认后，插件只有在目标账号及请求的模式都得到确认且没有游戏运行时才启动游戏。

### 注意事项

- 自动离线模式关闭时，插件只请求在线登录；Switch & Play 也会等待目标账号在线就绪后启动。
- 如果目标账号已经处于离线模式，不会再次请求切换模式。
- 如果当前平台或 Steam 更新移除了 `SteamClient.User.RestartAsUser` 或 `SteamClient.User.GoOffline` 等必需接口，插件会拒绝切换。
- 请先退出正在运行的游戏（包括通过外部启动器运行的 Proton/Wine 游戏），等 Steam 加载完成后再切号。

## 离线模式

自动离线模式默认开启。此功能**不保证仅离线认证**：Steam 可能先让目标账号在线登录，然后插件再请求进入离线模式。插件使用与 Steam 客户端相同的用户操作接口：

- `SteamClient.User.RestartAsUser(accountName)` 发起账号切换
- `SteamClient.User.GoOffline()` 请求进入离线模式
- `SteamClient.Apps.RunGame(...)` 在 Switch & Play 中启动游戏

插件不会停止 Steam 进程、修改网络、修改 `loginusers.vdf` 等 Steam 配置文件，也不会读取或填写账号密码、PIN、令牌或缓存凭据。Steam 仍负责全部身份验证、家长控制、离线资格、Family Sharing 和游戏许可判断。

Decky 后端只保存一条短期内存请求（登录阶段有效期 120 秒，离线模式阶段 60 秒）。Steam UI 重载后，前端会继续查询该请求并执行后续动作。出现以下情况时将停止后续动作：请求过期、账号与预期不符、模式未就绪、检测到游戏仍在运行、用户取消，或 Decky 后端重启。停止后续动作不会切回原账号，也不会自动重试，Steam 可能停留在在线状态。

## 开发

### 环境要求

- Node.js v18+
- pnpm v9+
- Python 3
- [Decky CLI](https://github.com/SteamDeckHomebrew/cli)

### 安装依赖与构建

```bash
pnpm install
pnpm run build
```

监听构建：

```bash
pnpm run watch
```

### 测试

```bash
python3 -B -m unittest test_switch_logs.py
node --test test_switch.cjs
```

也可以使用 `pnpm test` 运行两套测试。后端测试使用标准库和模拟的 Decky 模块；前端测试通过模拟 Steam 客户端状态验证切换流程，不会操作真实 Steam 账号。

类型检查（使用 `--skipLibCheck` 跳过依赖声明中的既有 JSX 问题）：

```bash
./node_modules/.bin/tsc --noEmit --skipLibCheck
```

开发与发布流程、故障记录和已知限制见 [docs/](docs/README.md)。

### 发布包结构

发布用的 zip 顶层目录为 `quick-user-switcher-offline/`，只包含运行所需文件：

```text
LICENSE
README.md
plugin.json
main.py
package.json
dist/index.js
index.js
py_modules/.keep
images/game-screen.png
images/plugin-screen.png
```

## 文档

- [开发过程记录](docs/development-log.md)：版本演进、关键故障、根因分析与测试记录
- [复盘与反思](docs/retrospective.md)：设计教训、安全边界、待验证事项与后续原则

## 贡献

欢迎提交 Pull Request。修改前请先查看 `docs/` 中的设计背景和限制，避免重新引入进程强制结束、网络修改、配置文件改写或自动回滚等高风险行为。

## 许可证

BSD-3-Clause，详见 [LICENSE](LICENSE)。

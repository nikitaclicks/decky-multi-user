# Quick User Switcher

A [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin for Steam Deck that simplifies switching between Steam accounts.

## Features

- **Quick Account Switching**: Switch between Steam accounts directly from the Quick Access Menu
- **Smart Game Detection**: Detects when a game is owned by a different account and offers one-click switching
- **Switch & Play**: Automatically launches games after switching to the correct account
- **Offline Switching**: Optionally start the target account in Steam's offline mode (enabled by default)
- **No More "Borrow" Dialogs**: Bypass the tedious borrow button when accessing Family Shared games on the same device

## Screenshots

| Quick Access Menu | Game Library |
|:-----------------:|:------------:|
| ![Plugin Screen](images/plugin-screen.png) | ![Game Screen](images/game-screen.png) |

## Installation

### From the Decky Plugin Store (Recommended)

1. Open the Quick Access Menu (QAM) on your Steam Deck
2. Navigate to the Decky Loader plugin tab (plug icon)
3. Open the plugin store
4. Search for "Quick User Switcher" and install

### Manual Installation

1. Download the latest release from the [Releases](https://github.com/nikitaclicks/decky-multi-user/releases) page
2. Extract to `~/homebrew/plugins/`
3. Restart Decky Loader

## Development

### Prerequisites

- Node.js v18+
- pnpm v9+
- [Decky CLI](https://github.com/SteamDeckHomebrew/cli)

### Setup

```bash
# Install dependencies
pnpm install

# Build the plugin
pnpm run build
```

### Development Workflow

```bash
# Watch mode for development
pnpm run watch

# Deploy to Steam Deck (requires VS Code tasks setup)
# See .vscode/tasks.json for available tasks
```

## Offline mode

The plugin panel has a **Switch in offline mode** toggle (on by default). When enabled, switching an account:

- sets `WantsOfflineMode` and `SkipOfflineModeWarning` for the target account in `loginusers.vdf`
- starts Steam with `-offline`

This is Steam's own offline mode. It does **not** bypass Family View, parental controls, or Family Sharing rules, and games that require an online connection may not start.

## How It Works

The plugin works by:
1. Reading Steam's `loginusers.vdf` to enumerate available accounts
2. Modifying `registry.vdf` and `loginusers.vdf` (including the optional offline flags) to switch accounts
3. Restarting Steam to apply the account change
4. Optionally queuing a game launch after the switch completes

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## License

BSD-3-Clause - see [LICENSE](LICENSE) for details.
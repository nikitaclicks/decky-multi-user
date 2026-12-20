# Quick User Switcher

A [Decky Loader](https://github.com/SteamDeckHomebrew/decky-loader) plugin for Steam Deck that simplifies switching between Steam accounts.

## Features

- **Account switching**: Select a saved account in the plugin. Steam handles the sign-in and any required verification.
- **Switch & Play**: Launch only once Steam reports both the requested account and mode.
- **Automatic offline mode**: Keep the system connected. The target account may sign in online before Steam switches to Offline Mode.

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

Automatic Offline Mode is on by default. This is **not offline-only authentication**. Steam may sign the target in online first. Select a saved account in the plugin. Steam handles any sign-in, PIN, parental controls, offline eligibility and licenses. The plugin uses the same client action as selecting an existing account in Steam, not a second account picker. It does not change the network, Steam configuration or startup preferences, or stop Steam processes.

Decky holds one short-lived request in memory across Steam UI reloads. After the target signs in and Steam services are ready, the plugin requests Offline Mode once if needed. Switch & Play waits for the target and requested mode before launching. Turning automatic Offline Mode off permits online login and requires online mode for Switch & Play. Switching and Switch & Play are refused while a game or Wine/Proton runtime is still running; exit the game completely and let Steam finish loading first. You can cancel pending actions in the panel. Expiry (120 seconds for login, 60 for mode), an unexpected account, or a Decky backend restart stops follow-up actions, never switches back, and may leave Steam online. A Steam update that removes the required client actions can prevent switching.

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## License

BSD-3-Clause - see [LICENSE](LICENSE) for details.
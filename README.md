# spammer

Configurable key spamer for World of Warcraft on Windows 10/11 and macOS. The project is a single top-level `spammer.py` module with a Tk GUI and a console mode.

## Requirements

- Python 3.14 or newer, as declared in `pyproject.toml`.
- macOS: the declared PyObjC Cocoa and Quartz packages.
- Windows: standard-library support only.
- Tkinter must be available in your Python installation.

## Install and run

Use [uv](https://docs.astral.sh/uv/) to create the environment and install the project:

```bash
uv sync
uv run spammer
```

Run console mode with a rate and key:

```bash
uv run spammer --console 5 --key 6
```

Use `--key n` for the letter N, `--key KP_6` for numpad 6, or `--numpad` as the numpad 6 shortcut. Other options are `--postmsg` to post directly to the WoW process, `--hold` to press only while WoW is focused, and `--force` to force input. Press Ctrl+C to stop console mode.

You can also run the module directly after installation:

```bash
uv run python -m spammer --console 5 --key 6
```

## Usage

- GUI: click “set key”, press any key, choose a rate and mode, then use the big ON/OFF toggle.
- Console: `--key NAME` accepts names such as `6`, `n`, or `KP_6`; `--numpad` is the numpad 6 shortcut.
- Modes: FLASH brings WoW to the front, presses, and restores focus. POST or POSTMSG sends directly to the WoW process without changing focus. HOLD presses only while WoW is in front.

Key, rate, and mode flags persist between runs:

- macOS: `~/Library/Application Support/keyspam/config.json`
- Windows: `%APPDATA%\keyspam\config.json`
- Linux: `~/.config/keyspam/config.json`

## Dependencies and platform notes

The TOML declares Cocoa and Quartz with macOS markers. Windows uses the standard library and does not need PyObjC. Window discovery matches owner names `wow` and `world of warcraft`.

Cache files and virtual environments are excluded by `.gitignore`; they are not needed to run or publish the project.

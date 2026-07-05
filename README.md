# atv-remote-cli

Control an Apple TV from your terminal, built on [pyatv](https://pyatv.dev).

## Install

```bash
git clone https://github.com/Engineer9118brov2/atv-remote-cli.git
cd atv-remote-cli
./install.sh
```

This creates a local virtualenv (`.venv`) and installs a `tv` command to
`~/bin`. Make sure `~/bin` is on your `PATH` (the installer will tell you if
it isn't).

## First-time setup

```bash
tv scan     # find Apple TVs on your network
tv pair     # pair with one (only needed once; asks for a PIN)
tv use      # pick which one is your default device
```

Pairing credentials are stored in `~/.pyatv.conf` (the same file pyatv's own
`atvremote` tool uses), and your default device choice is stored in
`~/.atvctl.json`.

If you have more than one Apple TV, `tv devices` lists them all and marks
which one is currently the default; `tv use <name>` switches it at any time,
and `--device <name>` overrides it for a single command.

## Usage

```bash
tv                  # interactive remote: arrow keys, Enter, Space, etc.
tv on / tv off       # power
tv up/down/left/right/ok/back   # navigation
tv play / tv pause / tv play_pause / tv stop
tv next / tv previous
tv vol+ / tv vol-
tv status            # what's currently playing
tv apps               # list installed apps
tv launch <bundle-id> # launch an app
```

Run `tv --help` for the full list of commands and aliases.

### Interactive remote keybindings

```
Arrow keys    navigate
Enter         select
Backspace     menu / back
Space         play / pause
h             home
t             top menu
g             guide
[ / ]         previous / next
- / =         volume down / up
o / O         power on / off
q             quit
```

## Multiple devices / multiple users

Every command accepts `--device NAME_OR_ID_OR_IP` to target a specific Apple
TV without touching your saved default, e.g.:

```bash
tv --device "Living Room" status
tv --device "Bedroom" on
```

Each user's default device and credentials live in their own home directory
(`~/.atvctl.json`, `~/.pyatv.conf`), so the same checkout can be shared by
multiple people/accounts on one machine.

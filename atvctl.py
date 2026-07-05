#!/usr/bin/env python3
"""Apple TV remote control CLI, built on pyatv.

Usage:
  atvctl.py                    interactive keyboard remote (default)
  atvctl.py scan                list Apple TVs found on the network
  atvctl.py pair [--protocol P] pair with a device and save credentials
  atvctl.py forget               clear the saved default device
  atvctl.py status               show what's currently playing
  atvctl.py apps                 list installed apps
  atvctl.py launch <bundle-id>   launch an app
  atvctl.py <action>              run a single action, e.g. play_pause, up, home

Add --device NAME_OR_ID_OR_IP (before the subcommand) to target a device other
than the saved default, e.g.:  atvctl.py --device "Living Room" status

Credentials are stored in ~/.pyatv.conf (the same file pyatv's own `atvremote`
tool uses), so pairing only needs to be done once.
"""
import argparse
import asyncio
import json
import logging
import os
import sys
import termios
import tty

import pyatv

logging.getLogger("pyatv").setLevel(logging.CRITICAL)
from pyatv.const import DeviceModel, OperatingSystem, PairingRequirement, Protocol
from pyatv.storage.file_storage import FileStorage

CONFIG_PATH = os.path.expanduser("~/.atvctl.json")

# Device models that are never an actual Apple TV (HomePods, AirPort base
# stations, etc. also show up via AirPlay/RAOP discovery on the same network).
NON_TV_MODELS = {
    DeviceModel.HomePod, DeviceModel.HomePodMini, DeviceModel.HomePodGen2,
    DeviceModel.AirPortExpress, DeviceModel.AirPortExpressGen2, DeviceModel.Music,
}
APPLE_TV_OPERATING_SYSTEMS = {OperatingSystem.TvOS, OperatingSystem.Legacy}

# Actions sent via atv.remote_control / atv.power / atv.audio. This list is
# only used for the interactive keyboard remote and --help; any method name
# on those interfaces can be run directly, e.g. `tv skip_forward 30`.
ACTIONS = [
    "up", "down", "left", "right", "select", "menu", "home", "top_menu",
    "guide", "play", "pause", "play_pause", "stop", "next", "previous",
    "volume_up", "volume_down", "turn_on", "turn_off",
]

# Short, easy-to-type aliases for common actions
ALIASES = {
    "on": "turn_on",
    "off": "turn_off",
    "ok": "select",
    "back": "menu",
    "vol+": "volume_up",
    "vol-": "volume_down",
}

# Interfaces searched, in order, when resolving an arbitrary command name.
# audio comes before remote_control so volume_up/volume_down resolve to the
# current (non-deprecated) implementation.
ACTION_INTERFACES = ["audio", "power", "remote_control", "keyboard"]

NAMED_COMMANDS = {"scan", "devices", "pair", "use", "forget", "status", "apps", "launch", "remote"}

PROTOCOL_NAMES = {p.name.lower(): p for p in Protocol}


def is_apple_tv(conf):
    info = conf.device_info
    if info.model in NON_TV_MODELS:
        return False
    return info.operating_system in APPLE_TV_OPERATING_SYSTEMS


def coerce(value):
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value

KEYBINDINGS = """\
Apple TV Remote -- keep this terminal focused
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
"""


def load_config():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH) as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def save_config(cfg):
    with open(CONFIG_PATH, "w") as f:
        json.dump(cfg, f, indent=2)


async def get_storage(loop):
    storage = FileStorage.default_storage(loop)
    await storage.load()
    return storage


async def scan_devices(loop, storage):
    atvs = await pyatv.scan(loop, timeout=5, storage=storage)
    return [c for c in atvs if is_apple_tv(c)]


async def pick_device(loop, storage, requested=None):
    atvs = await scan_devices(loop, storage)
    if not atvs:
        print(
            "No Apple TV found on the network. Make sure it's powered on and "
            "on the same network as this computer.",
            file=sys.stderr,
        )
        sys.exit(1)

    if requested:
        for c in atvs:
            if requested in (c.name, str(c.identifier), str(c.address)):
                return c
        print(f"No device matching '{requested}' found. Available:", file=sys.stderr)
        for c in atvs:
            print(f"  {c.name}  {c.address}", file=sys.stderr)
        sys.exit(1)

    cfg = load_config()
    default_id = cfg.get("default_identifier")
    if default_id:
        for c in atvs:
            if str(c.identifier) == default_id:
                return c

    if len(atvs) == 1:
        chosen = atvs[0]
    else:
        print("Multiple Apple TVs found:")
        for i, c in enumerate(atvs, 1):
            print(f"  {i}. {c.name}  ({c.address})")
        choice = input("Select a device by number: ").strip()
        try:
            chosen = atvs[int(choice) - 1]
        except (ValueError, IndexError):
            print("Invalid selection", file=sys.stderr)
            sys.exit(1)

    cfg["default_identifier"] = str(chosen.identifier)
    save_config(cfg)
    return chosen


async def connect_device(loop, storage, requested=None):
    conf = await pick_device(loop, storage, requested)
    if not any(s.credentials for s in conf.services):
        print(
            f"Warning: '{conf.name}' has no saved pairing credentials yet. "
            f"Run 'atvctl.py pair' first if commands fail to authenticate.",
            file=sys.stderr,
        )
    atv = await pyatv.connect(conf, loop, storage=storage)
    return atv, conf


async def cmd_scan(args, loop, storage):
    atvs = await scan_devices(loop, storage)
    if not atvs:
        print("No Apple TV found.")
        return
    cfg = load_config()
    default_id = cfg.get("default_identifier")
    for c in atvs:
        paired = [s.protocol.name for s in c.services if s.credentials]
        marker = "  <- default" if str(c.identifier) == default_id else ""
        print(f"{c.name}  {c.address}  id={c.identifier}  paired=[{', '.join(paired) or 'none'}]{marker}")


async def cmd_use(args, loop, storage):
    atvs = await scan_devices(loop, storage)
    if not atvs:
        print("No Apple TV found on the network.", file=sys.stderr)
        sys.exit(1)

    if args.target:
        for c in atvs:
            if args.target in (c.name, str(c.identifier), str(c.address)):
                chosen = c
                break
        else:
            print(f"No device matching '{args.target}' found. Available:", file=sys.stderr)
            for c in atvs:
                print(f"  {c.name}  ({c.address})", file=sys.stderr)
            sys.exit(1)
    else:
        print("Available Apple TVs:")
        for i, c in enumerate(atvs, 1):
            print(f"  {i}. {c.name}  ({c.address})")
        choice = input("Select a device by number: ").strip()
        try:
            chosen = atvs[int(choice) - 1]
        except (ValueError, IndexError):
            print("Invalid selection", file=sys.stderr)
            sys.exit(1)

    cfg = load_config()
    cfg["default_identifier"] = str(chosen.identifier)
    save_config(cfg)
    print(f"Default device set to '{chosen.name}' ({chosen.address})")


async def pair_protocol(conf, protocol, loop, storage):
    service = conf.get_service(protocol)
    if not service:
        return
    if service.pairing in (PairingRequirement.Unsupported, PairingRequirement.NotNeeded, PairingRequirement.Disabled):
        return
    if service.credentials:
        print(f"{protocol.name}: already paired, skipping")
        return

    print(f"\nPairing {protocol.name}...")
    try:
        pairing = await pyatv.pair(conf, protocol, loop, storage=storage)
    except Exception as e:
        print(f"{protocol.name}: cannot pair ({e})")
        return
    try:
        await pairing.begin()
        if pairing.device_provides_pin:
            pin = input(f"Enter the PIN shown on your Apple TV for {protocol.name}: ").strip()
            pairing.pin(pin)
        else:
            pin = "1111"
            pairing.pin(pin)
            print(f"Enter this PIN on your Apple TV: {pin}")
            input("Press Enter once you've entered it...")
        await pairing.finish()
        if pairing.has_paired:
            print(f"{protocol.name}: paired successfully")
        else:
            print(f"{protocol.name}: pairing failed")
    finally:
        await pairing.close()


async def cmd_pair(args, loop, storage):
    conf = await pick_device(loop, storage, args.device)
    if args.protocol:
        key = args.protocol.lower()
        if key not in PROTOCOL_NAMES:
            print(f"Unknown protocol '{args.protocol}'. Options: {', '.join(PROTOCOL_NAMES)}", file=sys.stderr)
            sys.exit(1)
        protocols = [PROTOCOL_NAMES[key]]
    else:
        protocols = [s.protocol for s in conf.services]

    for protocol in protocols:
        await pair_protocol(conf, protocol, loop, storage)

    await storage.save()
    print("\nDone. Credentials saved to ~/.pyatv.conf")


async def cmd_forget(args, loop, storage):
    cfg = load_config()
    cfg.pop("default_identifier", None)
    save_config(cfg)
    print("Cleared saved default device.")


async def cmd_status(args, loop, storage):
    atv, conf = await connect_device(loop, storage, args.device)
    try:
        try:
            app = atv.metadata.app
        except Exception:
            app = None
        playing = await atv.metadata.playing()
        print(f"App:      {app.name if app else '-'}")
        print(f"State:    {playing.device_state.name if playing.device_state else '-'}")
        print(f"Title:    {playing.title or '-'}")
        print(f"Artist:   {playing.artist or '-'}")
        print(f"Album:    {playing.album or '-'}")
        if playing.position is not None and playing.total_time:
            print(f"Position: {playing.position}/{playing.total_time}s")
    finally:
        atv.close()


async def cmd_apps(args, loop, storage):
    atv, conf = await connect_device(loop, storage, args.device)
    try:
        for app in await atv.apps.app_list():
            print(f"{app.name}  {app.identifier}")
    finally:
        atv.close()


async def cmd_launch(args, loop, storage):
    atv, conf = await connect_device(loop, storage, args.device)
    try:
        await atv.apps.launch_app(args.bundle_id)
        print(f"Launched {args.bundle_id}")
    finally:
        atv.close()


def resolve_action(atv, action):
    for iface_name in ACTION_INTERFACES:
        inst = getattr(atv, iface_name, None)
        method = getattr(inst, action, None) if inst else None
        if callable(method):
            return method
    return None


async def cmd_action(action, extra_args, device, loop, storage):
    action = ALIASES.get(action, action)
    atv, conf = await connect_device(loop, storage, device)
    try:
        method = resolve_action(atv, action)
        if method is None:
            print(f"Unknown command '{action}'.", file=sys.stderr)
            print(f"Known actions: {', '.join(ACTIONS)}", file=sys.stderr)
            sys.exit(1)
        call_args = [coerce(a) for a in extra_args]
        await method(*call_args)
        print(f"OK: {action}" + (f" {' '.join(extra_args)}" if extra_args else ""))
    except Exception as e:
        print(f"Error running '{action}': {e}", file=sys.stderr)
        sys.exit(1)
    finally:
        atv.close()


def getch():
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        return os.read(fd, 6)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)


async def run_interactive(atv):
    print(KEYBINDINGS)
    loop = asyncio.get_event_loop()
    rc = atv.remote_control
    power = atv.power

    key_actions = {
        b"\r": rc.select,
        b"\n": rc.select,
        b"\x7f": rc.menu,
        b"\x08": rc.menu,
        b" ": rc.play_pause,
        b"h": rc.home,
        b"t": rc.top_menu,
        b"g": rc.guide,
        b"[": rc.previous,
        b"]": rc.next,
        b"-": rc.volume_down,
        b"=": rc.volume_up,
        b"o": power.turn_on,
        b"O": power.turn_off,
    }
    arrow_actions = {b"A": rc.up, b"B": rc.down, b"C": rc.right, b"D": rc.left}

    async def safe_call(coro_fn):
        try:
            await coro_fn()
        except Exception as e:
            print(f"Error: {e}", file=sys.stderr)

    while True:
        b = await loop.run_in_executor(None, getch)
        if not b:
            continue
        if b in (b"q", b"Q", b"\x03"):
            print("\nQuitting.")
            break
        if b.startswith(b"\x1b") and len(b) > 1:
            action = arrow_actions.get(b[-1:])
            if action:
                await safe_call(action)
            continue
        action = key_actions.get(b)
        if action:
            await safe_call(action)


def print_help():
    print(__doc__)
    print(f"Named commands: {', '.join(sorted(NAMED_COMMANDS))}")
    print(f"Common actions: {', '.join(ACTIONS)}")
    print(f"Aliases: {', '.join(f'{k} -> {v}' for k, v in ALIASES.items())}")
    print(
        "\nAny other pyatv remote_control/power/audio method name also works "
        "as a command, with extra arguments passed through, e.g.:\n"
        "  tv skip_forward 30\n"
        "  tv set_position 120"
    )


def parse_args(argv):
    ns = argparse.Namespace(device=None, command=None, protocol=None, bundle_id=None, target=None, extra=[])
    positional = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok in ("-h", "--help"):
            print_help()
            sys.exit(0)
        elif tok == "--device":
            if i + 1 >= len(argv):
                print("--device requires a value", file=sys.stderr)
                sys.exit(2)
            ns.device = argv[i + 1]
            i += 2
        elif tok.startswith("--device="):
            ns.device = tok.split("=", 1)[1]
            i += 1
        elif tok == "--protocol":
            if i + 1 >= len(argv):
                print("--protocol requires a value", file=sys.stderr)
                sys.exit(2)
            ns.protocol = argv[i + 1]
            i += 2
        elif tok.startswith("--protocol="):
            ns.protocol = tok.split("=", 1)[1]
            i += 1
        else:
            positional.append(tok)
            i += 1

    if not positional:
        return ns

    ns.command = positional[0]
    rest = positional[1:]

    if ns.command == "launch":
        if not rest:
            print("usage: tv launch <bundle-id>", file=sys.stderr)
            sys.exit(2)
        ns.bundle_id = rest[0]
    elif ns.command == "use":
        ns.target = rest[0] if rest else None
    else:
        ns.extra = rest

    return ns


async def async_main(args):
    loop = asyncio.get_event_loop()
    storage = await get_storage(loop)

    if args.command in (None, "remote"):
        atv, conf = await connect_device(loop, storage, args.device)
        try:
            await run_interactive(atv)
        finally:
            atv.close()
    elif args.command in ("scan", "devices"):
        await cmd_scan(args, loop, storage)
    elif args.command == "pair":
        await cmd_pair(args, loop, storage)
    elif args.command == "use":
        await cmd_use(args, loop, storage)
    elif args.command == "forget":
        await cmd_forget(args, loop, storage)
    elif args.command == "status":
        await cmd_status(args, loop, storage)
    elif args.command == "apps":
        await cmd_apps(args, loop, storage)
    elif args.command == "launch":
        await cmd_launch(args, loop, storage)
    else:
        await cmd_action(args.command, args.extra, args.device, loop, storage)


def main():
    args = parse_args(sys.argv[1:])
    try:
        asyncio.run(async_main(args))
    except KeyboardInterrupt:
        print("\nInterrupted.")


if __name__ == "__main__":
    main()

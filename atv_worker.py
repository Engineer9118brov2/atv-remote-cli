#!/usr/bin/env python3
"""
Background worker that keeps a single pyatv connection and accepts newline JSON commands
over a Unix domain socket (~/.atv_remote.sock by default).

Usage: python3 ~/atv_worker.py

The worker will: discover and ask you to choose a device, connect with pyatv, then listen
for commands (JSON lines) such as: {"cmd":"right"} or {"cmd":"power","args":["off"]}
It executes commands with pyatv when possible and falls back to atvremote CLI if needed.
Responds with a short JSON status line per command.
"""

import asyncio
import json
import os
import sys
import shutil
import subprocess
import pyatv

SOCKET_PATH = os.path.expanduser('~/.atv_remote.sock')
ATVREMOTE_CMD = shutil.which('atvremote') or 'atvremote'

async def discover_and_choose(loop, address=None, identifier=None, background=False):
    # If address/identifier provided, try to auto-select without prompting
    print('Worker: discovering devices...')
    atvs = await pyatv.scan(loop, timeout=5)
    if not atvs:
        print('Worker: no Apple TV found')
        sys.exit(1)
    if address or identifier:
        # try to match
        for cfg in atvs:
            if address and str(getattr(cfg, 'address', '')).strip() == str(address).strip():
                print(f'Worker: auto-selected {cfg.name} {cfg.address} (address match)')
                return cfg
            if identifier and str(getattr(cfg, 'identifier', '')).strip() == str(identifier).strip():
                print(f'Worker: auto-selected {cfg.name} {cfg.address} (identifier match)')
                return cfg
        if background:
            print('Worker: no matching device for provided address/identifier')
            sys.exit(1)
    # interactive fallback
    print('Worker: found:')
    for i, cfg in enumerate(atvs, 1):
        name = getattr(cfg, 'name', None) or getattr(cfg, 'address', 'unknown')
        print(f"{i}. {name} {cfg.address}")
    choice = input('Worker: Enter device index (q to quit): ').strip()
    if choice.lower() == 'q':
        sys.exit(0)
    try:
        return atvs[int(choice)-1]
    except Exception:
        print('Worker: invalid')
        return await discover_and_choose(loop)


def safe_cmd(args):
    # fire-and-forget CLI call
    try:
        if os.environ.get('ATV_REMOTE_DEBUG'):
            print('Worker: spawning CLI:', args)
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception as e:
        print('Worker CLI spawn failed:', e)


async def handle_command(atv, cfg, data):
    cmd = data.get('cmd')
    args = data.get('args', []) or []
    res = {'cmd': cmd, 'ok': False}

    def find_and_call(action, *a):
        for attr in ('remote_control', 'remote', 'remote_control_client'):
            inst = getattr(atv, attr, None)
            if inst and hasattr(inst, action):
                return getattr(inst, action)(*a)
        if hasattr(atv, action):
            return getattr(atv, action)(*a)
        return None

    async def cli_fallback(name, *a):
        target = str(getattr(cfg, 'address', ''))
        cmd_args = [ATVREMOTE_CMD, '-s', target, name] + [str(x) for x in a]
        safe_cmd(cmd_args)
        return True

    try:
        trace = []
        # Special handling for power
        if cmd == 'power':
            trace.append(f'received power {args}')
            op = (args[0] if args else 'toggle')
            # try to read current power state first
            state = None
            try:
                c_state = find_and_call('power_state')
                if c_state:
                    try:
                        state = await asyncio.wait_for(c_state, timeout=0.4)
                        trace.append(f'power_state={state} (pyatv)')
                    except Exception:
                        trace.append('power_state timeout (pyatv)')
                        state = None
            except Exception as e:
                trace.append(f'power_state error (pyatv): {e}')
                state = None
            # If pyatv couldn't determine state, try CLI power_state
            if state is None:
                try:
                    target = str(getattr(cfg, 'address', ''))
                    if os.environ.get('ATV_REMOTE_DEBUG'):
                        print('Worker: trying CLI power_state')
                    out = subprocess.check_output([ATVREMOTE_CMD, '-s', target, 'power_state'], stderr=subprocess.STDOUT, text=True, timeout=1.0)
                    trace.append(f'power_state_cli_out={out.strip()}')
                    # parse simple outputs
                    s = out.strip().lower()
                    if 'on' in s or 'true' in s or 'awake' in s:
                        state = True
                    elif 'off' in s or 'false' in s or 'sleep' in s:
                        state = False
                except Exception as e:
                    trace.append(f'power_state CLI failed: {e}')
                    state = None
            # normalize
            is_on = None
            if isinstance(state, bool):
                is_on = state
            elif isinstance(state, str):
                is_on = state.lower() in ('on', 'true', 'awake', 'wakeup', 'active')
            trace.append(f'is_on={is_on}')

            # explicit on
            if op == 'on':
                trace.append('op=on')
                if is_on:
                    res['ok'] = True
                    res['trace'] = trace
                    if os.environ.get('ATV_REMOTE_DEBUG'):
                        print('Worker:', res)
                    return res
                c = find_and_call('turn_on') or find_and_call('wake')
                if c:
                    try:
                        await asyncio.wait_for(c, timeout=0.6)
                        trace.append('pyatv turn_on ok')
                        res['ok'] = True
                        res['trace'] = trace
                        if os.environ.get('ATV_REMOTE_DEBUG'):
                            print('Worker:', res)
                        return res
                    except Exception as e:
                        trace.append(f'pyatv turn_on failed: {e}')
                await cli_fallback('turn_on')
                trace.append('cli turn_on')
                res['ok'] = True
                res['trace'] = trace
                if os.environ.get('ATV_REMOTE_DEBUG'):
                    print('Worker:', res)
                return res

            # explicit off
            if op == 'off':
                trace.append('op=off')
                if is_on is False:
                    res['ok'] = True
                    res['trace'] = trace
                    if os.environ.get('ATV_REMOTE_DEBUG'):
                        print('Worker:', res)
                    return res
                c = find_and_call('turn_off') or find_and_call('suspend')
                if c:
                    try:
                        await asyncio.wait_for(c, timeout=0.6)
                        trace.append('pyatv turn_off ok')
                        res['ok'] = True
                        res['trace'] = trace
                        if os.environ.get('ATV_REMOTE_DEBUG'):
                            print('Worker:', res)
                        return res
                    except Exception as e:
                        trace.append(f'pyatv turn_off failed: {e}')
                await cli_fallback('turn_off')
                trace.append('cli turn_off')
                res['ok'] = True
                res['trace'] = trace
                if os.environ.get('ATV_REMOTE_DEBUG'):
                    print('Worker:', res)
                return res

            # toggle based on known state
            if is_on is True:
                trace.append('toggle -> off')
                c = find_and_call('turn_off') or find_and_call('suspend')
                if c:
                    try:
                        await asyncio.wait_for(c, timeout=0.6)
                        trace.append('pyatv turn_off ok')
                        res['ok'] = True
                        res['trace'] = trace
                        if os.environ.get('ATV_REMOTE_DEBUG'):
                            print('Worker:', res)
                        return res
                    except Exception as e:
                        trace.append(f'pyatv turn_off failed: {e}')
                await cli_fallback('turn_off')
                trace.append('cli turn_off')
                res['ok'] = True
                res['trace'] = trace
                if os.environ.get('ATV_REMOTE_DEBUG'):
                    print('Worker:', res)
                return res
            if is_on is False:
                trace.append('toggle -> on')
                c = find_and_call('turn_on') or find_and_call('wake')
                if c:
                    try:
                        await asyncio.wait_for(c, timeout=0.6)
                        trace.append('pyatv turn_on ok')
                        res['ok'] = True
                        res['trace'] = trace
                        if os.environ.get('ATV_REMOTE_DEBUG'):
                            print('Worker:', res)
                        return res
                    except Exception as e:
                        trace.append(f'pyatv turn_on failed: {e}')
                await cli_fallback('turn_on')
                trace.append('cli turn_on')
                res['ok'] = True
                res['trace'] = trace
                if os.environ.get('ATV_REMOTE_DEBUG'):
                    print('Worker:', res)
                return res

            # unknown state: try off then on
            trace.append('unknown state: try off then on')
            c_off = find_and_call('turn_off') or find_and_call('suspend')
            if c_off:
                try:
                    await asyncio.wait_for(c_off, timeout=0.5)
                    trace.append('pyatv turn_off ok')
                    res['ok'] = True
                    res['trace'] = trace
                    if os.environ.get('ATV_REMOTE_DEBUG'):
                        print('Worker:', res)
                    return res
                except Exception as e:
                    trace.append(f'pyatv turn_off failed: {e}')
            c_on = find_and_call('turn_on') or find_and_call('wake')
            if c_on:
                try:
                    await asyncio.wait_for(c_on, timeout=0.5)
                    trace.append('pyatv turn_on ok')
                    res['ok'] = True
                    res['trace'] = trace
                    if os.environ.get('ATV_REMOTE_DEBUG'):
                        print('Worker:', res)
                    return res
                except Exception as e:
                    trace.append(f'pyatv turn_on failed: {e}')
            await cli_fallback('turn_off')
            trace.append('cli turn_off')
            res['ok'] = True
            res['trace'] = trace
            if os.environ.get('ATV_REMOTE_DEBUG'):
                print('Worker:', res)
            return res

        # generic action
        c = find_and_call(cmd, *args)
        if c:
            try:
                await asyncio.wait_for(c, timeout=0.8)
                res['ok'] = True
                res['trace'] = trace if 'trace' in locals() else []
                if os.environ.get('ATV_REMOTE_DEBUG'):
                    print('Worker:', res)
                return res
            except Exception:
                # fall through to CLI
                pass
        # cli fallback
        await cli_fallback(cmd, *args)
        res['ok'] = True
        res['trace'] = trace if 'trace' in locals() else []
        if os.environ.get('ATV_REMOTE_DEBUG'):
            print('Worker:', res)
        return res
    except Exception as e:
        res['ok'] = False
        res['error'] = str(e)
        return res


async def client_connected(reader, writer, atv, cfg):
    addr = writer.get_extra_info('peername')
    while True:
        line = await reader.readline()
        if not line:
            break
        try:
            data = json.loads(line.decode().strip())
        except Exception:
            writer.write(b'{"ok":false,"error":"bad json"}\n')
            await writer.drain()
            continue
        out = await handle_command(atv, cfg, data)
        writer.write((json.dumps(out) + '\n').encode())
        await writer.drain()
    writer.close()
    await writer.wait_closed()


async def run_server(atv, cfg):
    if os.path.exists(SOCKET_PATH):
        try:
            os.remove(SOCKET_PATH)
        except Exception:
            pass
    server = await asyncio.start_unix_server(lambda r, w: client_connected(r, w, atv, cfg), path=SOCKET_PATH)
    os.chmod(SOCKET_PATH, 0o660)
    print('Worker: listening on', SOCKET_PATH)
    async with server:
        await server.serve_forever()


async def main():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('--address', help='Auto-select device by address')
    parser.add_argument('--id', dest='identifier', help='Auto-select device by identifier')
    parser.add_argument('--background', action='store_true', help='Run in background (non-interactive)')
    args = parser.parse_args()

    loop = asyncio.get_event_loop()
    cfg = await discover_and_choose(loop, address=args.address, identifier=args.identifier, background=args.background)
    print('Worker: connecting to', getattr(cfg, 'address', None))
    atv = await pyatv.connect(cfg, loop)
    try:
        await run_server(atv, cfg)
    finally:
        atv.close()


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print('Worker: interrupted')

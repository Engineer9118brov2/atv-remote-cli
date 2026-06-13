#!/usr/bin/env python3
"""
Persistent Apple TV remote using pyatv (no per-command process spawn).

Controls (when focused in terminal):
 - Arrow keys: navigate
 - Enter: Select
 - Space: Menu
 - 1: Pause
 - 2: Power off
 - 3: Home
 - q: Quit

Requires: pip install pyatv
Run: source ~/pyatv-venv/bin/activate && python3 ~/atv_remote_persistent.py

Notes: If your device isn't paired, run `atvremote wizard` or the manual pair commands before using this script.
"""

import asyncio
import sys
import os
import termios
import tty
import pyatv
import shutil
import subprocess
import socket
import json

ATVREMOTE_CMD = shutil.which('atvremote') or 'atvremote'
WORKER_SOCKET = os.path.expanduser('~/.atv_remote.sock')
WORKER_SCRIPT = os.path.expanduser('~/atv_worker.py')
DEBUG = bool(os.environ.get('ATV_REMOTE_DEBUG'))

async def discover_and_choose(loop):
    print('Discovering devices on the network...')
    atvs = await pyatv.scan(loop, timeout=5)
    if not atvs:
        print('No Apple TV found. Make sure it is on and on the same network.')
        sys.exit(1)
    print('Found devices:')
    for i, cfg in enumerate(atvs, 1):
        name = getattr(cfg, 'name', None) or getattr(cfg, 'address', 'unknown')
        print(f"{i}. {name} {cfg.address}")
    choice = input('Enter device index (q to quit): ').strip()
    if choice.lower() == 'q':
        sys.exit(0)
    try:
        idx = int(choice) - 1
        return atvs[idx]
    except Exception:
        print('Invalid choice')
        return await discover_and_choose(loop)


def getch_blocking():
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    try:
        tty.setraw(fd)
        # read up to 6 bytes
        b = os.read(fd, 6)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return b


async def run_remote(atv, cfg):
    # Helper to find remote instance and call action
    def find_and_call(action, *args, **kwargs):
        # prefer remote_control interface
        for attr in ('remote_control', 'remote', 'remote_control_client'):
            inst = getattr(atv, attr, None)
            if inst and hasattr(inst, action):
                coro = getattr(inst, action)(*args, **kwargs)
                return coro
        # fallback to atv facade methods
        if hasattr(atv, action):
            return getattr(atv, action)(*args, **kwargs)
        return None

    unsupported_actions = set()

    async def cli_fallback(name, *args):
        # Start atvremote as an async subprocess and don't wait for long; fire-and-forget for responsiveness
        try:
            target_obj = getattr(cfg, 'address', None)
            target = str(target_obj) if target_obj is not None else None
            cmd_args = [name] + [str(a) for a in args]
            if DEBUG:
                print('Client: CLI fallback ->', [ATVREMOTE_CMD, '-s', target] + cmd_args if target else [ATVREMOTE_CMD, '--id', getattr(cfg, 'identifier', '')] + cmd_args)
            if target:
                proc = await asyncio.create_subprocess_exec(ATVREMOTE_CMD, '-s', target, *cmd_args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            else:
                ident = getattr(cfg, 'identifier', '') or ''
                proc = await asyncio.create_subprocess_exec(ATVREMOTE_CMD, '--id', str(ident), *cmd_args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            # Don't await proc.communicate() to avoid blocking; let it run in background
            return True
        except FileNotFoundError:
            print('atvremote CLI not found for fallback')
            return False
        except Exception as e:
            print(f'atvremote fallback failed: {e}')
            return False

    async def send_to_worker(cmd, *args):
        # Try to connect to worker socket and send JSON command
        if not os.path.exists(WORKER_SOCKET):
            return False
        try:
            reader, writer = await asyncio.open_unix_connection(WORKER_SOCKET)
            payload = json.dumps({'cmd': cmd, 'args': list(args)}) + '\n'
            if DEBUG:
                print('Client: sending to worker:', payload.strip())
            writer.write(payload.encode())
            await writer.drain()
            # read a short response (non-blocking with timeout)
            ok = True
            try:
                line = await asyncio.wait_for(reader.readline(), timeout=0.35)
                if line:
                    try:
                        resp = json.loads(line.decode().strip())
                        if DEBUG:
                            print('Client: worker response:', resp)
                        ok = resp.get('ok', True)
                    except Exception:
                        if DEBUG:
                            print('Client: bad worker response:', line)
                        ok = False
            except asyncio.TimeoutError:
                # no response quickly is fine; assume worker accepted
                ok = True
            writer.close()
            await writer.wait_closed()
            return ok
        except Exception as e:
            if DEBUG:
                print('Client worker send failed:', e)
            return False

    preferred_actions = {}  # action -> 'pyatv'|'cli'

    async def prewarm_actions():
        # Probe a small set of common actions once to decide best backend (pyatv or CLI)
        probe_list = ['up', 'down', 'left', 'right', 'select', 'menu', 'play_pause', 'pause', 'turn_off', 'home']
        for act in probe_list:
            if act in preferred_actions:
                continue
            coro = find_and_call(act)
            if not coro:
                preferred_actions[act] = 'cli'
                continue
            try:
                await asyncio.wait_for(coro, timeout=0.35)
                preferred_actions[act] = 'pyatv'
            except Exception:
                preferred_actions[act] = 'cli'
            # brief pause between probes
            await asyncio.sleep(0.03)

    async def call_action(name, *args):
        # If worker running, send command there for minimal latency
        try:
            if await send_to_worker(name, *args):
                return True
        except Exception:
            pass

        # If preferred_actions set, use it
        backend = preferred_actions.get(name)
        if backend == 'cli':
            return await cli_fallback(name, *args)
        if backend == 'pyatv':
            coro = find_and_call(name, *args)
            if coro:
                try:
                    await asyncio.wait_for(coro, timeout=0.6)
                    return True
                except Exception as ex:
                    print(f'pyatv error for {name}: {ex}')
                    # fall through to CLI
        # Fallback path: try pyatv briefly, then cli
        coro = find_and_call(name, *args)
        if coro:
            try:
                await asyncio.wait_for(coro, timeout=0.45)
                preferred_actions[name] = 'pyatv'
                return True
            except Exception:
                preferred_actions[name] = 'cli'
        return await cli_fallback(name, *args)

    loop = asyncio.get_event_loop()
    print('\nConnected — focus this terminal for controls: arrows, Enter(select), space(menu), 1(pause), 2(power), 3(home), q(quit)')

    # Ensure worker is running (auto-start) for lowest latency
    async def ensure_worker_running():
        if os.path.exists(WORKER_SOCKET):
            return True
        # try to start worker script in background
        if os.path.exists(WORKER_SCRIPT):
            try:
                args = ['python3', WORKER_SCRIPT, '--background']
                # pass address to auto-select
                addr = getattr(cfg, 'address', None)
                if addr:
                    args += ['--address', str(addr)]
                env = os.environ.copy()
                if DEBUG:
                    env['ATV_REMOTE_DEBUG'] = '1'
                subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=env)
            except Exception:
                return False
            # wait briefly for socket to appear
            for _ in range(20):
                if os.path.exists(WORKER_SOCKET):
                    return True
                await asyncio.sleep(0.05)
        return False

    try:
        await ensure_worker_running()
    except Exception:
        pass

    # Pre-warm backend choice for common actions to avoid per-key probing latency
    try:
        await prewarm_actions()
    except Exception:
        pass

    def _done_callback(task, name):
        try:
            res = task.result()
            if isinstance(res, dict):
                ok = res.get('ok', True)
            else:
                ok = bool(res)
            print(f'Done: {name} (ok={ok})')
            if isinstance(res, dict) and 'trace' in res and res['trace']:
                print('  trace:', ' | '.join(res['trace'][:6]))
        except Exception as e:
            print(f'Done: {name} (error: {e})')

    def dispatch(name, *args):
        task = asyncio.create_task(call_action(name, *args))
        print(f'Ran: {name}')
        task.add_done_callback(lambda t, n=name: _done_callback(t, n))
        return task

    try:
        while True:
            # read key in executor (blocking)
            b = await loop.run_in_executor(None, getch_blocking)
            if not b:
                continue
            # handle q
            if b in (b'q', b'Q'):
                print('\nQuitting')
                break
            # Enter (select). Some terminals send \r or \n
            if b in (b'\r', b'\n'):
                dispatch('select')
                continue
            # Space -> menu
            if b == b' ':
                dispatch('menu')
                continue
            # Numbers
            if b == b'1':
                dispatch('pause')
                continue
            if b == b'2':
                dispatch('power')
                continue
            if b == b'3':
                dispatch('home')
                continue
            # Arrow keys escape sequences
            if b.startswith(b'\x1b'):
                last = b[-1:]
                if last == b'A':
                    dispatch('up')
                elif last == b'B':
                    dispatch('down')
                elif last == b'C':
                    dispatch('right')
                elif last == b'D':
                    dispatch('left')
                # ignore others
            # small sleep to yield
            await asyncio.sleep(0)
    except asyncio.CancelledError:
        pass


async def main():
    loop = asyncio.get_event_loop()
    cfg = await discover_and_choose(loop)

    # If user hasn't paired, advise to run the wizard
    settings = None
    try:
        settings = await pyatv.get_playback_info(cfg, loop)
    except Exception:
        # ignore
        pass

    print('Connecting to device...')
    atv = await pyatv.connect(cfg, loop)
    try:
        await run_remote(atv, cfg)
    finally:
        atv.close()

if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print('\nInterrupted')

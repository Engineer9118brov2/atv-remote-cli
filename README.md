# atv-remote-cli

Terminal Apple TV remote using pyatv and atvremote.

Features:
- Persistent worker that keeps a single pyatv connection (~/atv_worker.py)
- Terminal client that sends key commands to the worker (~/atv_remote_persistent.py)
- CLI fallback to atvremote for unsupported actions
- Debug traces via ATV_REMOTE_DEBUG=1

Quick start:
1. Create and activate Python venv and install pyatv:
   python3 -m venv ~/pyatv-venv && source ~/pyatv-venv/bin/activate && pip install pyatv
2. Run one-liner (auto-start worker, client):
   export ATV_REMOTE_DEBUG=1 && source ~/pyatv-venv/bin/activate && python3 ~/atv_remote_persistent.py

Worker socket: ~/.atv_remote.sock

See scripts in the repository for full details.

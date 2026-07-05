#!/usr/bin/env bash
# Sets up a virtualenv with pyatv and installs a `tv` command on your PATH.
set -e

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV_DIR="$REPO_DIR/.venv"

echo "Creating virtualenv at $VENV_DIR..."
python3 -m venv "$VENV_DIR"
"$VENV_DIR/bin/pip" install --quiet --upgrade pip
"$VENV_DIR/bin/pip" install --quiet pyatv

mkdir -p "$HOME/bin"
cat > "$HOME/bin/tv" <<EOF
#!/bin/bash
exec "$VENV_DIR/bin/python" "$REPO_DIR/atvctl.py" "\$@"
EOF
chmod +x "$HOME/bin/tv"

echo "Installed 'tv' -> $HOME/bin/tv"
if [[ ":$PATH:" != *":$HOME/bin:"* ]]; then
  echo
  echo "Add \$HOME/bin to your PATH (e.g. in ~/.zshrc or ~/.bashrc):"
  echo '  export PATH="$HOME/bin:$PATH"'
fi
echo
echo "Next steps:"
echo "  tv scan          # find your Apple TV"
echo "  tv pair          # pair with it (one-time)"
echo "  tv use           # pick it as your default device"
echo "  tv               # start the interactive remote"

#!/bin/sh
set -eu
umask 077
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
cd -- "$here"

explain_and_exit() {
    printf '%s\n' "$1" >&2
    if [ -t 0 ]; then
        printf 'Press Return to close. ' >&2
        read -r reply || :
    fi
    exit 1
}

[ "$(uname -s)" = Darwin ] || explain_and_exit 'This RamWeave release runs on macOS.'
PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
export PATH
python=${RAMWEAVE_PYTHON:-python3}
if ! "$python" -c 'import sys; sys.exit(sys.version_info < (3, 9))' >/dev/null 2>&1; then
    explain_and_exit 'RamWeave needs Python 3.9 or later available as python3 on this Mac.'
fi
[ -x /usr/bin/openssl ] || explain_and_exit 'RamWeave needs the macOS OpenSSL command at /usr/bin/openssl.'
exec "$python" -B "$here/mesh_menu.py"

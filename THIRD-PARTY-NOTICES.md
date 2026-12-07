# Third-party runtime notices

The Mac release ZIP contains RamWeave’s source files, launchers, participant guide and MIT licence. The following components are supplied by the participant’s installation and retain their own licences.

| Runtime component | Use in RamWeave |
| --- | --- |
| Python 3 and its standard library | Runs the menu, protocol and tests. The `ssl` module provides TLS and `sqlite3` takes consistent database snapshots. |
| macOS CommonCrypto | Performs the AES operations for encrypted file pieces using the installed system library. |
| The system OpenSSL-compatible command | `/usr/bin/openssl` creates a short-lived TLS certificate when a contributor starts. |
| macOS shell and utilities | Start the kit, show Finder selections and inspect local interfaces and process memory. |
| Tailscale | An existing Tailscale installation supplies private connectivity between Macs. RamWeave reads the local CLI’s status when this mode is selected. |

Consult the notices shipped with your Python, macOS and Tailscale installations for the terms applicable to those versions. The local tour works without Tailscale. [RamWeave licence](LICENSE)

# Contributing to RamWeave

You can help by running a handoff on two Macs, explaining where you got stuck, or contributing a change. Successful and failed trials are equally welcome. [Open an issue](https://github.com/finn-ship-it/ramweave/issues/new/choose)

## Write a field note or correct a page

Tell us what you tried, what happened and how someone else could check it. You can propose wording through the journal issue form or edit the page directly in a pull request. Both sites have a local preview. [Website sources and editorial guide](websites/README.md) · [Journal entry or correction form](https://github.com/finn-ship-it/ramweave/issues/new?template=journal-or-correction.yml)

## Run a useful two-Mac trial

1. Use two physical Macs whose owners have agreed to the test and which can already reach each other through Tailscale. Start with disposable data and keep the original. Record the kit version, macOS and Python versions on each machine. Use anonymous names such as Mac A and Mac B.
2. Open **Open RamWeave.command** on Mac A, choose to contribute, select **Tailscale**, and create a private invitation. Pass it privately to Mac B. In the menu on B, add the invitation and park a file. One copy is sufficient for this trial. Both machines need to stay awake through the transfer.
3. Close RamWeave on B after it confirms the park, leaving A’s contributor running. Reopen RamWeave on B, restore the ticket to a new path and compare the files. Run `shasum -a 256 original-file restored-file` locally. Record whether the digests match. Release the ticket and check A’s reserved bytes.
4. Record file size, offered RAM, network type, time to park and restore, and the release outcome. If possible, time your ordinary way of handing off the same file on the same connection. Explain which method you would use again and why. A third Mac can try pickup using just the ticket.

Keep invitations, tickets, keys, private IPs, hostnames, network identities, personal paths and original files out of public reports. A yes/no digest match, numerical timings and a short error code are enough. [Two-Mac trial form](https://github.com/finn-ship-it/ramweave/issues/new?template=two-mac-trial.yml)

## Work on the source

Use a writable clone on macOS with Python 3.9 or later, SQLite available through Python, and the system OpenSSL command. Run these checks from the repository root.

```sh
python3 -B -m unittest discover -v
./ram tour --json
```

The suite starts disposable contributors on loopback and removes its own working files. It covers allowance limits, placement across contributors, separate copies, grant and ticket permissions, withdrawal, interrupted transfers, byte-for-byte restoration and release packaging. Set `RAMWEAVE_PYTHON` to the absolute path of your chosen Python executable if you use a separate interpreter.

The menu is in `mesh_menu.py`. File parking, restoration and release live in `parcel.py`. The owner and invitation client are in `owner.py` and `contribution_client.py`. The SQLite handoff in `mesh_tour.py` is a small, complete example.

For a change, fork the repository, make a focused branch and open a pull request. Describe the behaviour before and after, the command you ran and the observed result. Include a regression test for a bug fix when practical. For a change to invitation or ticket formats, cover existing files and a peer running the earlier version. Constructive disagreement about the evidence is welcome. [Pull requests](https://github.com/finn-ship-it/ramweave/pulls)

## Build and check the download

The builder takes a fixed list of 16 source files, including the MIT licence, and fixes member order, timestamps and Unix permissions. Build in a fresh checkout of the release tag to compare with a published asset.

```sh
mkdir -p dist
python3 -B bundle.py dist/RamWeave-Mesh.zip
python3 -B bundle.py --check dist/RamWeave-Mesh.zip
shasum -a 256 dist/RamWeave-Mesh.zip
```

To check a downloaded release against its tag, run `python3 -B bundle.py --check /path/to/RamWeave-Mesh.zip` from that checkout. This compares every member’s bytes, path, mode and timestamp. Repeated builds with the same Python and compression library produce identical archive bytes. The SHA-256 of the v0.1.0 Mac kit is `3e27d4a299c6b9e490e3041c7a361976f4e1ca55543c21fa3820477bbef3ab18`.

# RamWeave Mesh

Leave a file in memory contributed by people you trust. Another Mac with your private pickup ticket can recover it while the contributors are available. The sender can close RamWeave after the transfer finishes.

## Try it on one Mac

Extract the whole ZIP into a writable local folder. Open **Open RamWeave.command** in Finder and choose **Try the mesh**. This edition uses an existing Python 3.9 or later and OpenSSL. The tour needs no account, internet connection or extra computer.

The tour opens a working SQLite project, lends memory from two separate processes and parks a snapshot on both. It closes the sender, removes its disposable example file and stops one contributor. A fresh process uses the ticket to recover the database and edits it. All example files and processes are removed when the tour ends. The tour always uses its own files.

## Use it with other people

1. Each participant unpacks the kit. For multiple computers, they need an existing private Tailscale network that permits connections between the participating Macs. Keep the kit in a writable folder. It creates a private state directory alongside the launcher. Choose a local folder outside shared or synced storage if you want the tickets to stay on this Mac.
2. A contributor opens the menu, chooses to contribute and sets a memory limit. Choose Tailscale for other Macs. Keep that contributor menu open and the Mac awake. Issue an invitation and give the invitation file privately to the sender. Each contributor decides who can use its offer.
3. The sender adds the invitation files in their menu and parks a file. Choose **one copy** to combine offers when a single offer is too small. Choose **two copies** to protect the transfer against the loss of a contributor. Each copy can span several offers, and the two groups have separate contributor identities. For protection against an actual computer shutting down, put those groups on different machines.
4. Keep the pickup ticket or give it privately to the intended recipient. After the sender has received confirmation it may quit. On a Mac that can reach the contributors, choose **Restore** and a new output path. Only the ticket is needed. Check the recovered file before releasing the contributions. Release works from the sender or recipient menu.
5. Contributors can inspect, withdraw or stop their offer. The recipient can keep the restored file after the offer has ended.

**For a live SQLite database**, use the snapshot option. It includes committed transactions in the journal and excludes unfinished edits. It needs temporary space on the sender for a consistent copy. For other formats, close or export the file first. A project made of several files should be exported as one archive.

## What the settings mean

- **Who holds the file.** The sender transfers encrypted pieces directly to invited contributors. No RamWeave server stores the data or arranges the transfer. Tailscale supplies connectivity for the private multi-computer setup.
- **Who can pick it up.** The ticket contains the location of the pieces and the keys to decrypt them. Anyone with the ticket and network access can restore or release that file. The ticket grants no permission to reserve fresh RAM. An invitation authorises a contribution and should also be kept private. If a ticket is moved manually and its permissions change, restore owner-only file permissions before using it.
- **How long it lasts.** The earliest lease or invitation expiry limits pickup. The current release caps a lease at 24 hours. Leave enough time for retrieval. Sleeping, disconnecting, stopping or losing power can make a contribution unavailable sooner. Keep the original when the file matters.
- **How much it holds.** Each contributor can offer up to 256 MiB. Encryption and page allocation use part of that allowance. Two copies require two full sets of capacity. macOS manages whether memory pages remain physically resident. These offers serve files and supported applications; they do not change the Mac's installed RAM.
- **What release means.** Reachable holders clear the reservation. If a holder is offline, RamWeave explicitly reports that it could not confirm the wipe. A ticket cannot revoke a recipient’s already recovered file.
- **Who this edition is for.** Trusted, invited participants. Joining a large public network of strangers requires further engineering and independent-host testing.

## Terminal

From this folder, run `./ram --help` for the commands or `./ram tour` for the local handoff. The equivalent file operations are:

```sh
./ram park drawing.zip --invite first.json --invite second.json --copies 2 --ticket pickup.json
./ram restore pickup.json --output recovered.zip
./ram release pickup.json
```

For a live database use `./ram park-db studio.sqlite` with the same invitation and ticket arguments. Scripts can read the JSON receipts on standard output. Use `./ram preflight` to check this Mac's Tailscale binding without contacting another participant.

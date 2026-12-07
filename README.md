# RamWeave

RamWeave lets people lend a bounded amount of RAM on their Mac to someone they trust. A sender can park a file or a live SQLite snapshot across invited contributors, pass a private pickup ticket to another Mac, then close RamWeave. The recipient uses the ticket to recover the file while enough contributors are available.

The longer-term aim is to make computing more accessible to people who cannot afford another machine. This first release handles temporary file storage. A Mac still needs enough local RAM and compute to run its own applications.

**[Download the Mac kit](https://github.com/finn-ship-it/ramweave/releases/latest/download/RamWeave-Mesh.zip)** · [Get involved](CONTRIBUTING.md) · [Write for the project journal](websites/README.md) · [Release notes](https://github.com/finn-ship-it/ramweave/releases)

## Try a handoff on one Mac

1. Unzip the kit into a writable folder on your Mac. You need Python 3.9 or later available as `python3`, and the macOS `/usr/bin/openssl` command.
2. Open **Open RamWeave.command** and choose **Try the mesh**. In Terminal you can also change into the extracted folder and run `./ram tour`.
3. Watch two contributors receive a live example database. The sender exits and one contributor leaves. A fresh recipient restores the database from the other contributor and saves a new edit.

The tour creates and removes its own example files. It runs over loopback and works offline. You can also run it from a source checkout.

```sh
git clone https://github.com/finn-ship-it/ramweave.git
cd ramweave
./ram tour
```

## Use it with someone you trust

Each participant needs the kit and access to the same private Tailscale network, with a route that permits the connection. The contributor chooses a limit, starts an offer and sends the invitation privately to the sender. The sender parks a file and can pass its pickup ticket to the recipient. The contributor can inspect or withdraw the offer at any time. [Participant guide](START%20HERE.md)

| Choice | What happens |
| --- | --- |
| One copy | A large file can use several contributions. All its pieces must remain available for pickup. |
| Two copies | Each copy has its own group of contributor identities. Put the groups on separate physical Macs to tolerate one machine going offline. |
| Park a live SQLite database | The sender takes a consistent snapshot with committed changes, including those still in the write-ahead log. |
| Release | Reachable contributors acknowledge clearing the reservation. The receipt identifies any holder whose release could not be confirmed. |

An invitation authorises a borrower to use an allowance. A pickup ticket contains the decryption keys and permits its holder to restore or release one file. Keep both private. Contributors store encrypted pieces and can observe sizes and timing. Sleep, withdrawal and expiry can end availability. Keep the original when the file matters.

Each contributor can set a limit of up to 256 MiB and a lease lasts at most 24 hours. The OS controls paging and compression. A storage allowance excludes the memory needed to run the process itself.

## What has been demonstrated

On one physical Mac, two contributor processes offering 1 MiB each stored and restored a 1,500,017-byte test image that neither offer could hold alone. A separate two-copy SQLite handoff recovered both committed edits after one contributor exited and excluded an unfinished edit. The automated tests and tour repeat these cases with generated inputs. Independent-Mac transfers and benefits on a real workload remain open questions.

If you have two Macs, an existing private network and a small disposable file, a measured trial would help. Developers can also repeat the suite, improve the documentation or propose a supported application handoff. [Contributor guide and trial instructions](CONTRIBUTING.md)

## Licence

RamWeave is released under the MIT licence. The kit uses software installed on the participant’s Mac. [MIT licence](LICENSE) · [Third-party runtime notices](THIRD-PARTY-NOTICES.md)

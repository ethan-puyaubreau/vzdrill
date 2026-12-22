# vzdrill

vzdrill restores a plain Proxmox `vzdump` archive as a throwaway container in a network with no way out, checks that
the service inside answers with recent data, records a verdict and destroys the container. It does not need Proxmox
Backup Server.

![From archive to verdict](docs/vzdrill.svg)

## Status

v0.1.0 is the first release. It has been tested in a lab only.

- Containers only. Virtual machine archives are reported as `SKIPPED`.
- Tested on a nested Proxmox VE 9.3 node with small Alpine and Debian containers: see
  [docs/integration.md](docs/integration.md).
- **Untested on Proxmox VE 8.**
- **Not yet run unattended** for several nights with the systemd timer.

It runs as root on a Proxmox node and creates and destroys guests there. Read [Safety](#safety) first, and start on a
node that you can afford to break.

## Install

Python 3.11 or later is needed; Proxmox VE 8 and 9 ship it. There are no other dependencies.

```sh
git clone --branch v0.1.0 https://github.com/ethan-puyaubreau/vzdrill
cd vzdrill
install -m 755 vzdrill /usr/local/sbin/vzdrill
```

Create `/etc/vzdrill.toml`. This is enough for a first drill of container 131:

```toml
storage = "local-lvm"                 # where the clone is created
archive_dirs = ["/var/lib/vz/dump"]   # used by "run --next" and "status"

[[guest.131.probe]]
type = "http"
url = "http://127.0.0.1:8080/"
```

Then:

```sh
vzdrill doctor                                              # checks the node and the config
vzdrill plan /var/lib/vz/dump/vzdump-lxc-131-*.tar.zst      # shows what would happen, changes nothing
vzdrill run  /var/lib/vz/dump/vzdump-lxc-131-*.tar.zst
```

`plan` and `run` take one archive: write its full name if the pattern matches several.

[examples/vzdrill.toml](examples/vzdrill.toml) shows every setting.

## Verdicts

| Exit code | Verdict | Meaning |
|---|---|---|
| 0 | `PASS` | It was restored, it started, and all its probes are green |
| 1 | `FAIL` | The archive is bad, or the service does not work once restored |
| 2 | `ERROR` | The drill could not be done; this says nothing about the backup |
| 3 | `BOOTED` | It starts, but no probe is configured, so the service was not tested |
| 4 | `SKIPPED` | Refused by a rule: privileged, template, virtual machine, not enough room |

The code is also 2 when the notification command or the metrics file fails, unless the verdict is `FAIL`.

## Probes

| Type | Green when |
|---|---|
| `tcp` | `host` (default `127.0.0.1`) accepts a connection on `port` |
| `http` | `url` answers with `expect_status` (default 200) and its body contains `expect_body`, if given |
| `exec` | `command`, run in the container without a shell, exits with 0 and prints exactly `expect_output`, if given |
| `fresh` | The newest file that matches `path` is at most `within` older than the archive |

`tcp` and `http` run in the network namespace of the container, so `127.0.0.1` is the container. TLS certificates are
not verified. Redirects are not followed.

`fresh` reads the file times in the archive, not in the running container, where a service may touch its files at start.
`path` must be the real path, without symbolic links; `*` also matches `/`.

A service that needs the Internet or another guest to start will not work in the drill, even if its backup is good.
Test its data with `exec` or `fresh` instead.

## Archives stored elsewhere

The archive can come from another machine as a stream, without a temporary copy:

```sh
f=vzdump-lxc-131-2026_01_31-02_00_00.tar.zst
ssh node vzdrill run --stdin --name 131 --date $f --size $(stat -c %s $f) < $f
```

`--size` lets vzdrill tell a cut connection (`ERROR`) from a truncated archive (`FAIL`). `--date` accepts a vzdump file
name or an ISO 8601 date, and is required by `max_age` and `fresh`, also for a file that was renamed. The dates in vzdump names are read in the time zone
of the node that runs vzdrill.

For a file, vzdrill checks `<archive>.sha256` when it exists. An uncompressed archive has no checksum of its own:
without a SHA-256, damage inside a file of the container goes unseen.

## Every night

```sh
cp examples/vzdrill.service examples/vzdrill.timer /etc/systemd/system/
systemctl enable --now vzdrill.timer
```

`run --next` drills the newest archive of one guest: first the guests that were never drilled, then the one drilled
longest ago. Restores write a lot; one guest per night is easier on a disk than all of them on Sunday.

- `vzdrill status` shows the last verdict and the last `PASS` of each guest, and those never drilled.
- `notify` runs a command with the JSON report on its standard input. Try it with `vzdrill notify-test`.
- `metrics_file` writes a file for the textfile collector of the Prometheus node exporter. Alert on the age of
  `vzdrill_last_pass_timestamp_seconds`: that also fires when vzdrill itself stops running.
- If a backup job takes all guests, exclude the VMID range of vzdrill (990000 to 990099 by default).

## Safety

A plain `pct restore` of a container brings back its bind mounts, host devices, hook scripts and address. Started next
to the original, such a clone can write to live data and take over the original's IP. vzdrill therefore:

- uses a new VMID in its own range, and never overwrites a guest;
- rebuilds the config of the clone from a list of known-safe keys, reads it back and checks it before the first start;
  what was dropped is in the report;
- attaches the clone to a bridge made for the run, with no uplink and no address, on which the node neither answers ARP
  nor forwards; it checks this before the start, and tests from inside that no address of the node answers;
- limits what it destroys to the guest of the run in its state file, proven by a run id in the guest's description;
- refuses to run when memory or storage would fall under a reserve, or during a `vzdump` job;
- only reads archives.

If vzdrill is killed, the clone can stay, with start at boot disabled. The next run refuses to start until
`vzdrill cleanup --apply` has removed it.

**Trust.** A drill runs the content of the archive as a container on your node. Use archives of your own guests only.
Privileged containers are refused unless `allow_privileged = true` is set for them.

[SPEC.md](SPEC.md) has the full design, the safety invariants and what was learnt while testing them.

## Development

```sh
python3 -m unittest discover tests     # needs Linux, zstd and gzip, but no Proxmox
ruff check vzdrill tests
```

`tests/integration.sh` runs the scenarios of the specification on a disposable Proxmox node. Do not run it on a node
that matters.

## Licence

MIT, see [LICENSE](LICENSE).

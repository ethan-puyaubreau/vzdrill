# vzdrill: specification (draft 1, target v0.1.0)

Status: **spec only, no code yet.** `[?]` marks what is still to be proven or decided (section 16).
Decisions in this draft are proposals until the author approves them.

![vzdrill, from archive to verdict](docs/vzdrill.svg)

## 1. Purpose

A backup that was never restored is a hope. `vzdrill` takes a plain Proxmox `vzdump` archive, restores it as a
throwaway guest in a network with no way out, checks that the service inside really answers with recent data,
records a verdict and destroys the guest.

It works **without Proxmox Backup Server**. The restore-testing projects found while preparing this spec all
start from PBS; many homelabs only have `vzdump` files on a disk, a NAS or another machine.

**Audience:** people running one to a few Proxmox VE nodes, who copy `vzdump` files somewhere.

**Success:** a new user drills a first container in under ten minutes, and later learns that a backup is bad
from vzdrill, not from a disaster.

### Goals

1. One command, one archive, one honest verdict.
2. Never harm the original guest, the host or the LAN, even when killed half-way.
3. Accept archives stored off the node, as a stream, without a temporary copy.
4. Say precisely *how much* was proven. "It booted" is not "it works".

### Non-goals for v0.1.0

Making or rotating backups, PBS, a web UI, a daemon, restoring over a real guest, cluster-wide scheduling,
guests that need another guest to work, untrusted archives, VMs (v0.2, section 13).

### Anti-goals

These would make the tool a failure even if it runs: a green result that proved nothing; a drill that touches
production data; a leftover guest nobody notices.

## 2. Approaches considered

| Approach | For | Against |
|---|---|---|
| **A. Command on a Proxmox node, wrapping `pct`** (proposed) | Uses the same restore path as a real disaster; no credentials to store | Runs as root on a node |
| B. Remote client using the Proxmox API | No install on the node | Archive must already be on a node storage; no way to run a command inside a container |
| C. Unpack the archive in Docker or a chroot | No Proxmox needed | Does not test what you will do on the bad day |

**Form:** a single Python file, standard library only, Python 3.11+ (PVE 8 and 9). TOML is read with `tomllib`.

## 3. What Proxmox does, and why a naive drill is dangerous

Read in the sources of `pve-container` 6.1.29 (PVE 9.3):

| Behaviour of a restore run as root | Consequence for a naive test |
|---|---|
| With only `--storage`, bind mounts from the backup are put back | The clone **writes to the live data** of the original |
| Raw `lxc.*` lines come back | Host devices and paths are mounted in the clone |
| `hookscript`, `dev[n]` and `features` come back | Host scripts run when the clone starts |
| `netN` comes back with the same bridge and IP | **Duplicate IP** with the running original |
| `onboot` comes back | The clone starts again after a reboot |
| When `--rootfs` is given, `mpN` are not recovered | This is the safe path, and the one used here |
| Restore from stdin passes no compression option to `tar`, and cannot read the config first | vzdrill decompresses and reads the config itself |

In the archives checked, `./etc/vzdump/pct.conf` is the first member. vzdrill relies on it and stops with `ERROR` if
the config is not among the first 16 members.

## 4. Safety invariants

Each one has a test (section 14). A violated invariant ends the run with `ERROR`, never `PASS`.

- **S1. New guest only.** The VMID is free cluster-wide and inside `vmid_range`. `--force` is never used.
- **S2. Configuration by allowlist.** The clone's config is rebuilt from known-safe keys. Unknown keys are dropped
  and listed in the report. A blocklist would miss the next Proxmox option.
- **S3. No host path or device.** No bind mount, `dev[n]`, raw `lxc.*` or `hookscript` in the final config.
- **S4. No way out.** The guest is attached only to a bridge with no uplink, no address and IPv6 disabled. This is
  checked before start, and tested from inside after start.
- **S5. No surprise restart.** `onboot=0`, no HA, no `startup`.
- **S6. Destroy only what we made.** Destruction needs all three: VMID in range, run id in the guest description,
  same run id in the local state file. `--destroy-unreferenced-disks` is never used.
- **S7. Do not starve the host.** Refuse if free memory or storage would fall under the configured reserve.
- **S8. One at a time.** A lock of our own, and no start while a `vzdump` job holds its lock on the node. The
  `vzdump` lock file always exists: what counts is whether it is held.
- **S9. Read-only on archives.** vzdrill never writes to, renames or deletes one.

**Trust:** archives must come from your own guests. A drill runs their content as a container on your node, with the
isolation Proxmox gives any container. Privileged containers are refused unless `allow_privileged = true` is set
for that guest.

## 5. Command line

```
vzdrill plan   <archive>            show the config, what is dropped, the space needed; changes nothing
vzdrill run    <archive>            drill one archive
vzdrill run    --stdin --name 131   drill a stream (--name selects the [guest.131] section)
vzdrill run    --next               newest archive of the guest whose last PASS is the oldest
vzdrill status                      last verdict per guest, its age, and guests never drilled
vzdrill cleanup [--apply]           list leftovers from interrupted runs; --apply destroys them (S6)
vzdrill doctor                      check node, bridge, storage, range, probes config
vzdrill notify-test                 send a test message through the real notification command
```

`run` options: `--keep` (leave the guest for debugging and print how to destroy it), `--json`, `--timeout`,
`--sha256` and `--size` (expected values for a stream), `--date` (archive date for a stream).

Archive kept on another machine:

```
ssh node vzdrill run --stdin --name 131 < vzdump-lxc-131-....tar.zst
```

| Exit code | Meaning |
|---|---|
| 0 | `PASS` |
| 1 | `FAIL`: the backup is bad, or the service does not work once restored |
| 2 | `ERROR`: the drill could not be done; says nothing about the backup |
| 3 | `BOOTED`: it starts, but no probe is configured, so the service was not tested |
| 4 | `SKIPPED`: refused by a rule (privileged, template, not enough room) |

`FAIL` and `ERROR` are separate on purpose: confusing "bad backup" with "full disk" teaches people to ignore alerts.

## 6. Configuration: `/etc/vzdrill.toml`

```toml
storage       = "local-lvm"            # where clones are created
vmid_range    = [990000, 990099]
archive_dirs  = ["/mnt/backup/dump"]   # used by --next and status
bridge        = "vzdrill0"             # created and removed by vzdrill
memory_reserve_mb = 2048
storage_reserve_percent = 10
boot_timeout  = "180s"
probe_timeout = "300s"                 # total time for probes to become green
notify        = ["/usr/local/bin/my-notify"]  # receives the JSON report on stdin
notify_on     = ["FAIL", "ERROR"]
metrics_file  = "/var/lib/prometheus/node-exporter/vzdrill.prom"  # optional

[guest.131]
max_age = "48h"                        # FAIL if the archive is older than this
[[guest.131.probe]]
type = "http"
url  = "http://127.0.0.1:8080/health"
expect_status = 200
expect_body   = "ok"

[guest.106]
allow_privileged = false
memory_mb = 1024                       # lower than the original if needed
[[guest.106.probe]]
type = "tcp"
port = 5432
[[guest.106.probe]]
type = "fresh"                         # proves the data is recent, not only present
path = "/var/lib/app/data.db"
within = "36h"                         # compared with the archive date, not with today
[[guest.106.probe]]
type = "exec"
command = ["sqlite3", "/var/lib/app/data.db", "PRAGMA integrity_check;"]
expect_output = "ok"
```

An unknown key is an error, not a warning: a typo in a probe must not turn into a weaker test.

## 7. Run, step by step

| # | Step | On failure |
|---|---|---|
| 1 | Take the lock, load the config, write the state file with a new run id | `ERROR` |
| 2 | Open the archive or stdin, decompress, start hashing the compressed bytes | see 7.1 |
| 3 | Read `pct.conf` from the first members, keep those bytes to replay them | `ERROR` |
| 4 | Build the plan: archive age, allowlist, sizes, memory, refusals | `SKIPPED`; `FAIL` if older than `max_age` |
| 5 | Create the bridge, check S4 | `ERROR` |
| 6 | `pct restore <vmid> -` with explicit volumes, network, `--unique 1`, `--onboot 0` and the marker | see 7.1 |
| 7 | Compare the hash with `<archive>.sha256` when present, or `--sha256` | `FAIL` |
| 8 | Rewrite the config from the allowlist, read it back, check S2, S3 and S5 | `ERROR` |
| 9 | Start; wait for init to settle | `FAIL` |
| 10 | Isolation test from inside the guest's network | `ERROR`, guest stopped at once |
| 11 | Run the probes, retrying until green or `probe_timeout` | `FAIL` |
| 12 | Stop, destroy, remove the bridge, write the report, notify | `ERROR` if anything is left |

From step 6 on, any failure still goes through step 12.

Files and streams use **the same path** (`pct restore <vmid> -` fed with an uncompressed tar), so the off-node case
is not a second, less tested, mode. The privileged flag is always passed explicitly, because Proxmox cannot read it
from a stream beforehand.

### 7.1 Bad archive or bad node?

When the restore fails, vzdrill looks at which side broke. Decompression error, truncated tar or hash mismatch is
`FAIL`. Storage, lock or permission errors are `ERROR`. If it cannot tell, the verdict is `ERROR` and the raw output is
kept in the report.

### 7.2 Volumes

`rootfs` and each `mpN` that is a real volume **included in the backup** are created with their original size.
Bind and device mounts, and volumes not selected for backup, are left out and listed as "not in this backup". That
list is useful in itself: it is what you would lose.

The full configured size must fit in the free space minus the reserve, even on thin storage. A thin pool that fills up
can stop every guest on it.

### 7.3 Allowlist

Kept: `arch`, `ostype`, `hostname`, `cores`, `cpulimit`, `memory` (capped), `swap`, `unprivileged`,
`features` (`nesting`, `keyctl` only), `cmode`, `tty`, `entrypoint`, `env`, `rootfs`, `mpN` volumes.
Rewritten: `netN`, `description`, `onboot`, `tags`. Everything else is dropped.

`lxc.idmap` equal to the Proxmox default is dropped, as it changes nothing. Any other mapping is `SKIPPED`.
Templates are `SKIPPED`.

### 7.4 Network

- Every `netN` keeps its name and static addresses, and moves to the drill bridge. VLAN tag, firewall and rate go away.
- `ip=dhcp` becomes a static address from `198.51.100.0/24`, so boot does not wait for a server that is not there.
- An address configured only inside the guest is left alone; DHCP there may slow the boot, which `boot_timeout` covers.

## 8. Probes

| Type | Does | Runs |
|---|---|---|
| `tcp` | Connects to `host` (default `127.0.0.1`) and `port` | In the guest's network namespace, with the node's tools |
| `http` | GET, checks the status and optionally the body; TLS certificates are not verified | same |
| `exec` | Runs a command, checks exit code and optionally the output | In the guest, through `pct exec` |
| `fresh` | The newest file matching `path` is less than `within` older than the archive | In the guest |

`tcp` and `http` enter the network namespace with `nsenter`: nothing is needed in the guest, and services bound to its
own address are reachable. `exec` takes a list, never a shell string.

`fresh` compares against the state **before** the clone started: the file times are read at step 8, on the stopped
guest. Otherwise the service would touch its files at start and make stale data look recent.

**Expected limit:** a service that needs the Internet or another guest at startup may fail in the sandbox although its
backup is good. Use a probe that tests the data (`exec`, `fresh`) for those.

## 9. Isolation details

The bridge is created at run time with `ip link`, never in `/etc/network/interfaces`. Before start vzdrill checks:
no member other than ours, no IPv4 or IPv6 address, `disable_ipv6=1`. Without the last one, the node's link-local
address would let the clone talk to the node.

After start, from the guest's network, a connection to each of the node's own addresses and to its default gateway must
fail. One success stops the guest at once and gives `ERROR`.

## 10. State, report, metrics

- `/var/lib/vzdrill/current.json`: the running drill, written atomically before each change.
- `/var/lib/vzdrill/history.jsonl`: one line per run, append-only.

```json
{"run":"20260101T031500-7f3a","guest":"131","archive":"vzdump-lxc-131-….tar.zst","archive_age_h":25.4,
 "verdict":"PASS","reached":"probes","hash":"verified","restore_s":74,"boot_s":9,
 "probes":[{"type":"http","ok":true,"after_s":4}],
 "dropped":["hookscript","lxc.mount.entry"],"not_in_backup":["mp0 /srv/media"],"leftovers":[]}
```

`restore_s` and `boot_s` give a measured recovery time, on this node and this storage.

Metrics, one series per guest: `vzdrill_last_run_timestamp_seconds`, `vzdrill_last_pass_timestamp_seconds`,
`vzdrill_last_verdict{verdict=…}`, `vzdrill_restore_seconds`. The recommended alert is on the **age of the last pass**:
it also fires when vzdrill itself stops running.

If the notification command fails, the verdict is kept, the failure is stored in the history, and the exit code is 2
unless it was already 1. `notify-test` exists so that a dead channel is found before it matters.

## 11. Interruptions

| Event | Result |
|---|---|
| Ctrl-C or SIGTERM | Normal cleanup, verdict `ERROR` |
| Stream cut | The partial guest is removed; verdict `ERROR`, not `FAIL` |
| Kill -9 or power loss | The guest may stay, with `onboot=0`. The next command prints a warning, and `run` refuses until `cleanup --apply` |
| Marker or state file missing | vzdrill does not destroy; it prints the VMID and the manual command |

A cut stream and a truncated file look alike in a tar. A file is `FAIL`. For a stream, the caller can pass `--size`:
fewer bytes than announced is `ERROR`; the right number of bytes with a broken tar is `FAIL`. Without `--size`, a stream
that ends early is `ERROR`, because the cause is unknown.

## 12. Deployment

- Copy one file to `/usr/local/sbin/vzdrill` and create the config. A `.deb` can come later.
- `examples/` holds a systemd service and timer: `vzdrill run --next`, one guest per night, outside the backup window.
- Restores write a lot. Drill on a healthy disk, and prefer one guest per night to everything on Sunday.
- If native backup jobs use "all guests", exclude the VMID range.

## 13. v0.2: virtual machines

Same verdicts, same invariants, different mechanics:

- `qmrestore -` accepts a stream. The config has to be read from the VMA header `[?]`.
- The allowlist must also drop `args`, `hookscript`, `hostpci`, `usb`, `virtiofs`, `serial`, `parallel` and any disk
  that is a host path.
- Probes run from a separate network namespace attached to the drill bridge, so the node itself gets no address on it.
- `agent` probe: the QEMU guest agent answers. Without an agent or a probe, a VM is only known to be running: `BOOTED`
  would claim too much, so it gets its own wording `[?]`.

## 14. Tests and acceptance

**Unit, no Proxmox:** allowlist on hostile configs (bind mounts, devices, hooks, unknown keys, pending section,
snapshots); size and memory rules; config errors; verdict table; replay of the config bytes gives an identical tar.

**Integration, on a disposable nested Proxmox:**

| # | Scenario | Expected |
|---|---|---|
| 1 | Healthy container, HTTP probe | `PASS`, nothing left |
| 2 | Same with the original **running** | `PASS`, original never loses its network |
| 3 | Original has a writable bind mount | Host file unchanged, mount listed as not in backup |
| 4 | Archive with one flipped byte | `FAIL` |
| 5 | Truncated archive | `FAIL` as a file; `ERROR` as a stream shorter than `--size` |
| 6 | Service disabled in the guest | `FAIL`, although it boots |
| 7 | Stale data | `FAIL` through `fresh` |
| 8 | No probe | `BOOTED`, exit 3, never `PASS` |
| 9 | Kill -9 during restore, then during probes | `cleanup` finds and removes the guest |
| 10 | A real guest sits in the VMID range | Never touched |
| 11 | Bridge given an uplink by hand | `ERROR`, the guest is not started |
| 12 | Storage too small | `SKIPPED`, before any write |
| 13 | Debian and Alpine guests, privileged with and without the flag | As specified |

**Release gate:** all of these on PVE 8 and PVE 9, and seven nights in a row on the author's lab.

## 15. Milestones

| Step | Content | Done when |
|---|---|---|
| M0 | Throwaway spike on the lab: streamed restore, config rewrite, bridge, `nsenter` | The M0 questions below are answered |
| M1 | `plan`, `doctor`, allowlist, unit tests | Hostile configs are all refused or cleaned |
| M2 | `run`, `cleanup`, scenarios 1 to 13 | All green on PVE 9 |
| M3 | `--next`, `status`, metrics, notification, PVE 8 | Seven nights unattended |
| M4 | README, examples, demo recording, public v0.1.0 | A stranger succeeds from the README alone |

## 16. Risks and open questions

- `[?]` Does a guest start cleanly after its config was rewritten outside `pct set`? M0.
- `[?]` Does `pct start` accept a bridge that exists only at run time? The code reads `/sys/class/net`, so it should. M0.
- `[?]` Reliable "init has settled" signal on Alpine (OpenRC). M0.
- `[?]` Which reading of the file times for `fresh` on a stopped guest: `pct mount`, or the tar headers during the
  restore? M0.
- `[?]` Reading the config from a streamed VMA, and the wording for a VM without a probe. v0.2.
- **Proxmox may change its restore behaviour.** The final config is read back and checked at each run, so a change gives
  `ERROR`, not a silent leak.
- **Competition.** A PBS project could add `vzdump` support. The simple scope and off-node streams are the difference.

## 17. Repository

Public, generic, in English, MIT licence `[?]`. No hostname, address, guest name or topology from the author's
infrastructure. Real configuration and notes live in a private folder outside the repository.

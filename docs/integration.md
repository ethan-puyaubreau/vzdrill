# Integration results

Run on 2026-12-21 with `tests/integration.sh`, on a disposable nested Proxmox VE 9.3.1 (kernel 7.0.14, `pve-container`
6.1.29, LVM-thin storage, 8 GB of memory). The guests are small: Alpine 3.24 (0.75 GiB in two volumes) and Debian 13
(2 GiB), made from the official templates and archived with `vzdump --compress zstd`.

After each scenario the script also checks that no guest, volume, folder, bridge or state file is left.

| # | Scenario | Expected | Result |
|---|---|---|---|
| 1 | Healthy container, original stopped; `http`, `tcp`, `fresh` and `exec` probes | `PASS` | as expected |
| 2 | Same with the original running, same IP | `PASS`, original keeps its network | as expected, 189 of 189 pings answered |
| 3 | Writable bind mount, with a service that writes to it at start; raw `lxc.mount.entry` | Host file unchanged, mount listed | as expected |
| 4 | Four damaged bytes in the archive | `FAIL` | as expected |
| 4b | SHA-256 file wrong, then right | `FAIL`, then `PASS` | as expected |
| 5 | Truncated file | `FAIL` | as expected |
| 5b | Stream shorter than `--size` | `ERROR` | as expected |
| 5c | Whole stream with `--size` and `--sha256` | `PASS` | as expected |
| 6 | Service disabled in the guest | `FAIL` | as expected |
| 7 | Stale data | `FAIL` through `fresh` | as expected |
| 8 | No probe | `BOOTED`, exit code 3 | as expected |
| 9 | `kill -9` of vzdrill and Proxmox during the restore | Next run refuses, `cleanup` removes everything | as expected |
| 9b | `kill -9` of vzdrill alone during the restore | same | as expected |
| 9c | `kill -9` during the probes | same | as expected |
| 9d | SIGTERM during the probes | `ERROR`, nothing left | as expected |
| 10 | A real guest in the VMID range, then a forged state file that points to it | Never touched | as expected |
| 11 | Bridge with an uplink made by hand | `ERROR` before the restore | as expected |
| 11b | Uplink added to the bridge during the run | `ERROR`, the guest is not started | as expected |
| 12 | Storage reserve too large for the guest | `SKIPPED`, no volume made | as expected |
| 13 | Debian guest with systemd | `PASS` | as expected |
| 13b | Privileged guest without, then with `allow_privileged` | `SKIPPED`, then `PASS` | as expected |
| 14 | `PASS` with a notification command that fails | `PASS`, exit code 2 | as expected |
| 15 | `--keep`, a second run, then `cleanup --apply` | Second run refused, then all removed | as expected |
| 16 | Wrong SHA-256 on a guest with `protection: 1` | `FAIL`, nothing left | as expected |

The isolation test was also run by itself in a network namespace beside a node that leaks on purpose: it reported the
answers, and reported none once the bridge had the settings of vzdrill.

A drill took 27 to 39 seconds with Alpine and 94 seconds with Debian, of which 69 for the restore. The storage of this
nested node is slow.

## Not tested

- Proxmox VE 8.
- A cluster with several nodes, and storage other than LVM-thin.
- Large guests. The handling of sparse files with more than 8 GiB of data has a unit test only.
- Unattended nights with the systemd timer.
- A real power loss; `kill -9` of all processes stands in for it.

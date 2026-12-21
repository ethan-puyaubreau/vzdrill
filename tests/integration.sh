#!/bin/bash
# Integration scenarios of SPEC.md section 14. Run as root on a DISPOSABLE Proxmox VE node only.
#
#   integration.sh setup      make test containers (990100 to 990102) and their archives
#   integration.sh 1 4 13b    run some scenarios, one after the other: vzdrill allows one drill at a time
#   integration.sh clean      destroy the test containers and everything else made here
#
# It expects ./vzdrill next to this script's parent folder, an Alpine and a Debian template on
# the storage "local", and room for about 4 GiB on "local-lvm".
W=${W:-/srv/vzdrill-test}
D=$W/dump
STORAGE=local-lvm
VZDRILL=${VZDRILL:-$(dirname "$(readlink -f "$0")")/../vzdrill}
ALPINE=$(pveam list local | awk '/alpine-/ {print $1}' | tail -1)
DEBIAN=$(pveam list local | awk '/debian-13/ {print $1}' | tail -1)
vz() { "$VZDRILL" --config "${CONFIG:-$W/vzdrill.toml}" "$@"; }
archive() { ls $D/vzdump-lxc-"$1"-*.tar.zst | tail -1; }
result() { if [ "$2" = ok ]; then echo "ok    $1"; else echo "FAIL  $1: $2"; touch $W/failed; fi; }

# leftovers: guests in the drill range, their volumes and folders, the bridge, the state file
leftovers() {
  ls /etc/pve/lxc /var/lib/lxc | grep -E '^9900[0-9][0-9]' | grep -v "^${KEEP:-none}"
  pvesm list $STORAGE | grep -E 'vm-9900[0-9][0-9]-' | grep -v "vm-${KEEP:-none}-"
  ls -d /sys/class/net/vzdrill0 /var/lib/vzdrill/current.json 2>/dev/null
}

# expect NAME VERDICT EXIT TEXT ARGS...: run a drill, compare, and check that nothing is left
expect() {
  local name=$1 verdict=$2 code=$3 text=$4 rc out left t=$SECONDS; shift 4
  out=$(vz run --json "$@" 2>>$W/progress.log); rc=$?
  echo "$out" >> $W/reports.jsonl
  left=$(leftovers)
  if [ $rc != "$code" ] || ! grep -q "\"verdict\": \"$verdict\"" <<< "$out"; then result "$name" "code $rc, $out"
  elif ! grep -qF -- "$text" <<< "$out"; then result "$name" "'$text' is not in $out"
  elif [ -n "$left" ]; then result "$name" "left behind: $left"
  else result "$name ($verdict, $((SECONDS - t)) s)" ok; fi
}

setup() {
  set -e
  mkdir -p $D $W/bind $W/ro; echo original > $W/bind/marker; chown -R 100000:100000 $W/bind
  ip link add vztest0 type bridge; ip addr add 192.0.2.1/24 dev vztest0; ip link set vztest0 up
  cat > $W/web <<'E'
#!/sbin/openrc-run
command=/usr/bin/nc
command_args="-lk -p 8080 -e /usr/local/bin/reply"
command_background=true
pidfile=/run/web.pid
start_pre() { date +%s >> /data/started; [ -d /shared ] && echo "written by $(hostname)" >> /shared/marker; return 0; }
E
  printf '#!/bin/sh\nread l\nprintf "HTTP/1.0 200 OK\\r\\nContent-Length: 3\\r\\n\\r\\nok\\n"\n' > $W/reply
  printf '[Unit]\nAfter=network.target\n[Service]\nExecStart=/bin/python3 -m http.server 8080 -d /srv/www\n[Install]\nWantedBy=multi-user.target\n' > $W/web.service
  pct create 990100 "$ALPINE" --hostname t-alpine --unprivileged 1 --rootfs $STORAGE:0.5 --memory 256 --swap 0 --cores 1 \
    --mp0 $W/bind,mp=/shared --mp1 $STORAGE:0.25,mp=/data,backup=1 --mp2 $STORAGE:0.25,mp=/scratch,backup=0 \
    --net0 name=eth0,bridge=vztest0,ip=192.0.2.10/24,gw=192.0.2.1 --onboot 1
  echo "lxc.mount.entry: $W/ro srv/ro none bind,create=dir 0 0" >> /etc/pve/lxc/990100.conf
  pct create 990101 "$DEBIAN" --hostname t-debian --unprivileged 1 --features nesting=1 --rootfs $STORAGE:2 --memory 512 \
    --swap 0 --cores 2 --net0 name=eth0,bridge=vztest0,ip=dhcp,ip6=auto
  pct create 990102 "$ALPINE" --hostname t-priv --unprivileged 0 --rootfs $STORAGE:0.5 --memory 256 --swap 0 \
    --net0 name=eth0,bridge=vztest0,ip=192.0.2.12/24
  pct set 990102 --protection 1     # must not stop the cleanup of a clone
  pct start 990100; pct start 990101; sleep 10
  pct push 990100 $W/web /etc/init.d/web --perms 755; pct push 990100 $W/reply /usr/local/bin/reply --perms 755
  pct exec 990100 -- sh -c 'echo d2 > /data/data.db; touch -d "2020-01-01 00:00" /data/stale.db; rc-update add web; rc-service web start'
  pct exec 990101 -- mkdir -p /srv/www; pct push 990101 $W/web.service /etc/systemd/system/web.service
  pct exec 990101 -- sh -c 'echo ok > /srv/www/health; systemctl enable --now web'
  for i in 990100 990102 990101; do vzdump $i --mode snapshot --compress zstd --dumpdir $D; done
  config; echo READY
}

config() {
  printf '#!/bin/sh\ncat >> %s/notified.jsonl\necho >> %s/notified.jsonl\n' $W $W > $W/notify; chmod +x $W/notify
  cat > $W/vzdrill.toml <<E
storage = "$STORAGE"
archive_dirs = ["$D"]
memory_reserve_mb = 1024
probe_timeout = "20s"
notify = ["$W/notify"]
metrics_file = "$W/vzdrill.prom"
[guest.990100]
max_age = "7d"
probe = [
  { type = "http", url = "http://127.0.0.1:8080/", expect_body = "ok" },
  { type = "tcp", host = "192.0.2.10", port = 8080 },
  { type = "fresh", path = "/data/data.db", within = "36h" },
  { type = "exec", command = ["cat", "/data/data.db"], expect_output = "d2" },
]
[guest.990101]
probe = [{ type = "http", url = "http://127.0.0.1:8080/health", expect_body = "ok" }]
[guest.990102]
allow_privileged = true
probe = [{ type = "exec", command = ["true"] }]
[guest.stale]
probe = [{ type = "fresh", path = "/data/stale.db", within = "36h" }]
[guest.slow]
probe = [{ type = "exec", command = ["sleep", "15"] }]
E
}

wait_for() { for _ in $(seq 100); do eval "$1" && return 0; sleep 0.3; done; return 1; }
slow_stream() { head -c 3000000 "$A"; sleep 25; }     # leaves the restore half done

scenario() {
  A=$(archive 990100); local B=$W/variant.tar.zst before after lost
  case $1 in
  1) pct stop 990100; expect "1 healthy container, original stopped" PASS 0 '"hash": "absent"' "$A"; pct start 990100 ;;
  2) ping -i 0.2 192.0.2.10 > $W/ping.txt & before=$(cat /sys/class/net/vztest0/brif/veth990100i0/ifindex 2>/dev/null)
     expect "2 original running" PASS 0 '"probes"' "$A"; pkill -INT -f 'ping -i 0.2 192.0.2.10'; sleep 0.3
     lost=$(grep -oE '[0-9.]+% packet loss' $W/ping.txt)
     [ "$lost" = "0% packet loss" ] && result "2 the original never lost its network ($(grep -c 'bytes from' $W/ping.txt) replies)" ok || result 2 "$lost" ;;
  3) before=$(sha256sum $W/bind/* ; ls -lA --full-time $W/bind)
     expect "3 writable bind mount" PASS 0 '"not_in_backup": ["mp0 /shared", "mp2 /scratch"]' "$A"
     after=$(sha256sum $W/bind/* ; ls -lA --full-time $W/bind)
     [ "$before" = "$after" ] && result "3 the host files did not change" ok || result 3 "host file changed" ;;
  4) cp "$A" $B; printf '\x5a\xa5\x5a\xa5' | dd of=$B bs=1 seek=2000000 conv=notrunc status=none
     expect "4 damaged byte" FAIL 1 "bad archive" --name 990100 --date "$A" $B ;;
  4b) sha256sum "$D/vzdump-lxc-990102"*.zst > "$A.sha256"; expect "4b wrong SHA-256 file" FAIL 1 '"hash": "mismatch"' "$A"
     sha256sum "$A" > "$A.sha256"; expect "4b right SHA-256 file" PASS 0 '"hash": "verified"' "$A"; rm "$A.sha256" ;;
  5) head -c 3000000 "$A" > $B; expect "5 truncated file" FAIL 1 "bad archive" --name 990100 --date "$A" $B ;;
  5b) expect "5b stream shorter than --size" ERROR 2 "expected" --stdin --name 990100 --date "$A" --size "$(stat -c %s "$A")" < <(head -c 3000000 "$A") ;;
  5c) expect "5c whole stream" PASS 0 '"hash": "verified"' --stdin --name 990100 --date "$A" --size "$(stat -c %s "$A")" \
       --sha256 "$(sha256sum "$A" | cut -c1-64)" < <(cat "$A") ;;
  6) zstd -dcq "$A" > $W/v.tar; tar --delete -f $W/v.tar ./etc/runlevels/default/web; zstd -qf $W/v.tar -o $B; rm $W/v.tar
     expect "6 service disabled" FAIL 1 "probe 1 (http)" --name 990100 --date "$A" $B ;;
  7) expect "7 stale data" FAIL 1 "older than the archive" --name stale "$A" ;;
  8) expect "8 no probe" BOOTED 3 "not tested" --name none "$A" ;;
  9) (vz run --stdin --name 990100 --date "$A" < <(slow_stream) > /dev/null 2>&1) &
     wait_for 'mount | grep -q /var/lib/lxc/990000/rootfs/data'; sleep 2
     pkill -9 -f 'vzdrill .*run --stdin'; pkill -9 -f 'restore 990000|UPID.*990000|tar xpf'; sleep 1
     finish_kill "9 kill -9 of everything during the restore" ;;
  9b) (vz run --stdin --name 990100 --date "$A" < <(slow_stream) > /dev/null 2>&1) &
     wait_for 'mount | grep -q /var/lib/lxc/990000/rootfs/data'; sleep 2; pkill -9 -f 'vzdrill .*run --stdin'
     finish_kill "9b kill -9 of vzdrill alone during the restore" ;;
  9c) (vz run --name slow "$A" > /dev/null 2>&1) & wait_for 'pct status 990000 2>/dev/null | grep -q running && pgrep -f "sleep 15" >/dev/null'
     pkill -9 -f 'vzdrill .*run --name slow'; sleep 1; finish_kill "9c kill -9 during the probes" ;;
  9d) (vz run --name slow "$A" > $W/term.txt 2>&1; echo "code $?" >> $W/term.txt) & wait_for 'pgrep -f "sleep 15" >/dev/null'
     pkill -TERM -f 'vzdrill .*run --name slow'; wait
     if grep -q 'ERROR.*SIGTERM' $W/term.txt && grep -q 'code 2' $W/term.txt && [ -z "$(leftovers)" ]; then result "9d SIGTERM during the probes" ok
     else result 9d "$(cat $W/term.txt; leftovers)"; fi ;;
  10) pct create 990000 "$ALPINE" --hostname real --unprivileged 1 --rootfs $STORAGE:0.1 --memory 64 > /dev/null 2>&1
     before=$(cat /etc/pve/lxc/990000.conf); KEEP=990000 expect "10 real guest in the range" PASS 0 '"PASS"' "$A"
     echo '{"run":"forged","guest":"1","vmid":990000,"step":"guest","storage":"'$STORAGE'","bridge":"vzdrill0","bridge_created":false}' > /var/lib/vzdrill/current.json
     vz cleanup --apply > $W/forged.txt; [ $? = 2 ] && grep -q 'not touched' $W/forged.txt && [ "$before" = "$(cat /etc/pve/lxc/990000.conf)" ] \
       && pvesm list $STORAGE --vmid 990000 | grep -q disk-0 && result "10 the real guest is not touched, even with a forged state file" ok || result 10 "$(cat $W/forged.txt)"
     rm /var/lib/vzdrill/current.json; pct destroy 990000 > /dev/null ;;
  11) ip link add vzdrill0 type bridge; ip link add vzup0 type dummy; ip link set vzup0 master vzdrill0
     vz run --json "$A" > $W/up.txt 2>/dev/null; [ $? = 2 ] && grep -q 'unexpected member vzup0' $W/up.txt && ! grep -q '"reached": "restore"' $W/up.txt \
       && [ -d /sys/class/net/vzdrill0 ] && result "11 bridge with an uplink: ERROR before the restore" ok || result 11 "$(cat $W/up.txt)"
     ip link del vzdrill0; ip link del vzup0 ;;
  11b) ip link add vzup0 type dummy
     (wait_for '[ -d /sys/class/net/vzdrill0 ]' && ip link set vzup0 master vzdrill0) &
     vz run --json "$A" > $W/up.txt 2>/dev/null; [ $? = 2 ] && grep -q 'not isolated' $W/up.txt && ! grep -q '"reached": "boot"' $W/up.txt \
       && ! pct status 990000 >/dev/null 2>&1 && result "11b uplink added during the run: ERROR, never started" ok || result 11b "$(cat $W/up.txt)"
     ip link del vzup0; vz cleanup --apply > /dev/null; [ -z "$(leftovers)" ] || result 11b "$(leftovers)" ;;
  12) sed 's/^storage = .*/&\nstorage_reserve_percent = 99/' $W/vzdrill.toml > $W/small.toml
     before=$(pvesm list $STORAGE | md5sum); CONFIG=$W/small.toml expect "12 storage too small" SKIPPED 4 "not enough room" "$A"
     [ "$before" = "$(pvesm list $STORAGE | md5sum)" ] || result 12 "a volume was made" ;;
  13) expect "13 Debian guest" PASS 0 '"PASS"' "$(archive 990101)" ;;
  13b) expect "13b privileged without the flag" SKIPPED 4 "privileged" --name none "$(archive 990102)"
     expect "13b privileged with the flag" PASS 0 '"PASS"' "$(archive 990102)" ;;
  14) sed "s#^notify = .*#notify = [\"/bin/false\"]\nnotify_on = [\"PASS\"]#" $W/vzdrill.toml > $W/deaf.toml
     CONFIG=$W/deaf.toml expect "14 PASS with a dead notification channel" PASS 2 "notify_error" "$(archive 990102)" ;;
  15) vz run --keep "$(archive 990102)" > /dev/null 2>&1; pct status 990000 | grep -q running && ! vz run "$A" > /dev/null 2>&1
     finish_kill "15 --keep, then cleanup" ;;
  16) (expect "16 wrong SHA-256 on a protected guest" FAIL 1 "does not match" --sha256 "$(printf '0%.0s' {1..64})" "$(archive 990102)") ;;
  *) echo "no scenario $1"; exit 1 ;;
  esac
}

# the next run must refuse, cleanup must list, then remove
finish_kill() {
  local listed; vz run "$A" > $W/refused.txt 2>&1; [ $? = 2 ] && grep -q 'cleanup --apply' $W/refused.txt || result "$1" "the next run did not refuse"
  listed=$(vz cleanup); [ -n "$(leftovers)" ] && grep -q 'did not finish' <<< "$listed" || result "$1" "nothing listed"
  vz cleanup --apply > $W/cleanup.txt; [ -z "$(leftovers)" ] && result "$1: cleanup removed everything" ok || result "$1" "$(cat $W/cleanup.txt; leftovers)"
}

clean() {
  vz cleanup --apply
  for i in 990100 990101 990102; do pct stop $i; pct set $i --protection 0; pct destroy $i; rm -rf /var/lib/lxc/$i; done
  ip link del vztest0; rm -rf $W /var/lib/vzdrill /run/vzdrill.lock
}

case $1 in
setup | clean | config) $1 ;;
*) rm -f $W/failed; for s in "$@"; do scenario "$s"; done; [ ! -e $W/failed ] ;;
esac

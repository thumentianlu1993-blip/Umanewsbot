#!/usr/bin/env bash
# 仅供一个文件属主合同。PG 由普通用户启动，两个进程始终禁网且不具备 capabilities。
set -euo pipefail
[[ ! -S /var/run/docker.sock ]]
if [[ "$1" == database ]]; then
  [[ "$(id -u):$(id -g)" == 10001:10001 ]]
  initdb -D /tmp/pgdata -A trust --encoding=UTF8 --no-locale >/tmp/pg-init.log
  pg_ctl -D /tmp/pgdata -l /tmp/postgres.log -o '-h 127.0.0.1 -p 5432 -k /tmp' -w start
  createuser -h 127.0.0.1 -U tester --superuser bounded_ci
  createdb -h 127.0.0.1 -U tester -O bounded_ci bounded_ci
  touch /tmp/database-ready
  exec sleep 660
fi
[[ "$1" == run && "$3" == root-django && "$(id -u):$(id -g)" == 0:0 ]]
for flag in CapBnd CapEff CapPrm CapInh CapAmb; do
  awk -v key="$flag:" '$1==key && $2 ~ /^0+$/ {ok=1} END {exit !ok}' /proc/self/status
done
awk '$1=="NoNewPrivs:" && $2==1 {ok=1} END {exit !ok}' /proc/self/status
for ((attempt=0; attempt<90; attempt++)); do
  [[ -f /tmp/database-ready ]] && break
  sleep 1
done
[[ -f /tmp/database-ready ]]
mkdir /tmp/work
cp -R /source/. /tmp/work/
cd /tmp/work
git init -q
git add -Af .
test_commit=$(git hash-object -t commit -w /control/test-commit.raw)
[[ "$(git write-tree)" == "$(git rev-parse "$test_commit^{tree}")" ]]
git update-ref refs/heads/impact "$test_commit"
git symbolic-ref HEAD refs/heads/impact
exec python scripts/test_plan_worker.py "$@"

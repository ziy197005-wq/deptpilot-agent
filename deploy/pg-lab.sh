#!/usr/bin/env bash
# Only for a fresh Ubuntu 24.04 lab, never reconfigure an existing database.
set -euo pipefail
umask 077
cd "$HOME/nanobot"
if [[ -e .env.rag || -d /etc/postgresql/16/main ]]; then
  echo "已有数据库集群或配置，停止初始化。" >&2
  exit 1
fi
sudo env DEBIAN_FRONTEND=noninteractive apt-get -o Acquire::Retries=6 install -y --no-install-recommends postgresql-16 postgresql-16-pgvector
sudo pg_conftool 16 main set port 55432
sudo pg_conftool 16 main set listen_addresses localhost
sudo pg_conftool 16 main set shared_buffers 64MB
sudo pg_conftool 16 main set max_connections 24
sudo pg_ctlcluster 16 main restart
secret=$(python3 -c 'import secrets; print(secrets.token_hex(32))')
printf 'NANOBOT_RAG_PASSWORD=%s\n' "$secret" > .env.rag
cd /tmp
sudo -u postgres createuser -p 55432 --no-superuser --no-createdb --no-createrole nanobot
printf '%s\n%s\n' "$secret" "$secret" | sudo -u postgres psql -X -v ON_ERROR_STOP=1 -p 55432 -c '\password nanobot'
sudo -u postgres createdb -p 55432 -O nanobot knowledge
sudo -u postgres psql -X -v ON_ERROR_STOP=1 -p 55432 -d knowledge -c 'CREATE EXTENSION vector'
PGPASSWORD="$secret" psql -X -v ON_ERROR_STOP=1 -h 127.0.0.1 -p 55432 -U nanobot -d knowledge -c "SELECT vector_dims('[1,2,3]'::vector)"

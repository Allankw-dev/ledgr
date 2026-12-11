#!/bin/sh
# Adds DB_LATENCY_MS of delay to every packet the API sends to its database, so a round trip costs about that much
# more. 0 (the default) means the database is next door, as when the API and the database share a region.
# Production today: the API is in Render's Oregon region and the database in Supabase's Frankfurt one.
set -e

if [ "${DB_LATENCY_MS:-0}" -gt 0 ]; then
    DB_IP=$(getent hosts "${DB_HOST:-loadtest-db}" | awk '{print $1}')
    tc qdisc add dev eth0 root handle 1: prio
    tc qdisc add dev eth0 parent 1:3 handle 30: netem delay "${DB_LATENCY_MS}ms"
    tc filter add dev eth0 protocol ip parent 1:0 prio 3 u32 match ip dst "$DB_IP"/32 flowid 1:3
    echo "entrypoint: +${DB_LATENCY_MS} ms on every packet to the database at $DB_IP"
fi

exec "$@"

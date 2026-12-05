#!/usr/bin/env bash
# End-to-end check through the Kong gateway: register -> me -> refresh -> rate limit.
set -euo pipefail
GW=${GW:-http://localhost:8000}
EMAIL="smoke-$(date +%s)@example.com"
json() { python3 -c "import json,sys; print(json.load(sys.stdin)[\"$1\"])"; }

echo "1. register $EMAIL"
REG=$(curl -fsS -X POST "$GW/auth/register" -H 'content-type: application/json' \
  -d "{\"email\":\"$EMAIL\",\"password\":\"smoke-test-pass\",\"display_name\":\"Smoke\",\"device_name\":\"curl\",\"platform\":\"web\"}")
AT=$(echo "$REG" | json access_token)
RT=$(echo "$REG" | json refresh_token)

echo "2. /auth/me"
curl -fsS "$GW/auth/me" -H "Authorization: Bearer $AT" -D - -o /dev/null | grep -i x-request-id

echo "3. refresh rotates the token"
NEW_RT=$(curl -fsS -X POST "$GW/auth/refresh" -H 'content-type: application/json' \
  -d "{\"refresh_token\":\"$RT\"}" | json refresh_token)
[ "$NEW_RT" != "$RT" ] && echo "   rotated ok"

echo "4. login rate limit (10/min per IP, shared by both auth replicas)"
for i in $(seq 1 12); do
  code=$(curl -s -o /dev/null -w '%{http_code}' -X POST "$GW/auth/login" \
    -H 'content-type: application/json' -d '{"email":"nobody@example.com","password":"x"}')
  printf '%s ' "$code"
done
echo
echo "Expect 401s, then 429 once the bucket is empty."

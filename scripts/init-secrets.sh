#!/bin/sh
# Create the secret files docker compose mounts at /run/secrets/. Safe to re-run: existing files are kept.
#
#   ./scripts/init-secrets.sh
#
# Generated for you: oauth2_proxy_cookie_secret, redis_password.
# Fill in yourself:  github_oauth_client_secret, and ONE of anthropic_api_key / claude_code_oauth_token.
set -eu
cd "$(dirname "$0")/.."
umask 077  # files readable by you only
mkdir -p secrets
chmod 700 secrets

random() { python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode(), end="")'; }

create() {  # create <name> [generated value]
  if [ -e "secrets/$1" ]; then
    echo "keep     secrets/$1"
  else
    printf '%s' "${2:-}" > "secrets/$1"
    if [ -n "${2:-}" ]; then echo "generate secrets/$1"; else echo "create   secrets/$1  <- fill this in"; fi
  fi
}

create oauth2_proxy_cookie_secret "$(random)"
create redis_password "$(random)"
create github_oauth_client_secret
create anthropic_api_key
create claude_code_oauth_token

echo
echo "Next: put your GitHub OAuth app's client secret in secrets/github_oauth_client_secret and a Claude"
echo "credential in secrets/anthropic_api_key (or secrets/claude_code_oauth_token). See SECURITY.md."

# Source this file in operator scripts on the VM. kv_get <secret-name> prints the secret from the
# platform Key Vault, read with the VM's managed identity. Use it only in a command substitution
# (X=$(kv_get name)): the value never appears on a command line, where `ps` would show it.
# .env is read by scripts/azure/provision.sh only (to fill Key Vault); nothing else reads it.

kv_get() {
  local root kv
  root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
  kv="$(grep -E '^KEY_VAULT_NAME=' "$root/.azure-resources.env" 2>/dev/null | cut -d= -f2)"
  [ -n "$kv" ] || { echo "KEY_VAULT_NAME missing in .azure-resources.env (run scripts/azure/provision.sh)" >&2; return 1; }
  az account show -o none 2>/dev/null || az login --identity -o none || return 1
  az keyvault secret show --vault-name "$kv" -n "$1" --query value -o tsv
}

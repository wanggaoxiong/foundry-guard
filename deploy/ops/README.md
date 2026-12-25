# Foundry Guard — VM ops scripts

Both scripts are idempotent bash, print each step, and never echo secrets or tokens.

## `vm-stage0-harden.sh` — stage-0 VM hardening (Ubuntu/Debian)

```bash
./deploy/ops/vm-stage0-harden.sh          # dry-run: report only, changes nothing
./deploy/ops/vm-stage0-harden.sh --yes    # apply (uses sudo when not root)
```

What it does:

1. `apt-get update && apt-get -y upgrade`. Runs only with `--yes`. A dry-run lists the upgradable packages instead.
2. Installs and enables `unattended-upgrades` and writes `/etc/apt/apt.conf.d/20auto-upgrades`
   (`Update-Package-Lists "1"`, `Unattended-Upgrade "1"`). The allowed update sources stay the Ubuntu default
   (`-security`) from `50unattended-upgrades`.
3. Tells you if a reboot is needed (`/var/run/reboot-required`).
4. Lists listening TCP sockets (`ss -tlnp`). It warns if **8787** or **18787** is bound to `0.0.0.0` / `[::]`.
   If you get that warning, add an **Azure NSG** rule that denies those ports from the Internet, or bind
   Foundry Guard to `127.0.0.1` and publish it through Cloudflare Tunnel. The tunnel connects outbound, so it
   needs no inbound rule.
5. Shows `ufw status`. The script never turns ufw on, because the Azure NSG is the network boundary.

## `backup-db-to-blob.sh` — SQLite backup to Azure Blob (Managed Identity)

```bash
# One backup now (the default --data-dir is <repo>/.foundry-guard-data)
./deploy/ops/backup-db-to-blob.sh --account <storageacct> --container <container> \
    [--prefix foundry-guard] [--data-dir /path/to/.foundry-guard-data] [--client-id <user-assigned-MI-client-id>]

# Run it every day at 03:30 local time (Persistent=true catches up on missed runs). Re-running rewrites the units.
./deploy/ops/backup-db-to-blob.sh --install-timer --account <storageacct> --container <container>
#   without sudo: installs a systemd --user service+timer (and tries `loginctl enable-linger`)
#   with sudo:    installs a system service+timer in /etc/systemd/system with User=$SUDO_USER
```

- Takes a consistent snapshot of `foundry_guard_live.db` with the python3 `sqlite3` online-backup API, so the
  service can keep running. The snapshot goes into a private temp dir (umask 077, deleted on exit), then the
  script runs `PRAGMA quick_check`, gzips it and uploads it as a Block Blob (`PUT`, `x-ms-version: 2021-08-06`).
- Blob name: `<prefix>/foundry_guard_live-<hostname>-<UTC YYYYmmddTHHMMSSZ>.db.gz`.
- Gets its token from IMDS (`resource=https://storage.azure.com/`). The token goes into a 0600 header file. It
  never appears in argv, the environment or the logs.
- The script exits non-zero on any failure. Check with `systemctl [--user] status foundry-guard-blob-backup.service`.
- **`.master.key` is never uploaded.** Without it, nobody can decrypt the encrypted secrets in the DB. Store it
  separately in Azure Key Vault (the script reminds you once), for example:
  `az keyvault secret set --vault-name <kv> --name foundry-guard-master-key --file <data-dir>/.master.key --encoding base64`

### Required Azure setup (one time)

```bash
RG=<resource-group>; VM=<vm-name>; SA=<storageacct>; CONTAINER=<container>

# 1. Turn on the VM's system-assigned managed identity
az vm identity assign -g "$RG" -n "$VM"
PRINCIPAL_ID="$(az vm show -g "$RG" -n "$VM" --query identity.principalId -o tsv)"

# 2. Create the container (private) if it doesn't exist
az storage container create --account-name "$SA" -n "$CONTAINER" --auth-mode login

# 3. Grant "Storage Blob Data Contributor" scoped to that container only
SA_ID="$(az storage account show -n "$SA" --query id -o tsv)"
az role assignment create \
  --assignee-object-id "$PRINCIPAL_ID" --assignee-principal-type ServicePrincipal \
  --role "Storage Blob Data Contributor" \
  --scope "${SA_ID}/blobServices/default/containers/${CONTAINER}"
```

New role assignments can take a few minutes to start working. If you use a user-assigned identity instead,
assign that identity to the VM, grant it the same role and pass `--client-id <its clientId>`. We recommend
turning on soft delete or a lifecycle/immutability policy on the container to control how long backups are kept.

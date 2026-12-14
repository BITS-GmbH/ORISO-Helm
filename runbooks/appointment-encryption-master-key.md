# Appointment encryption master key

UserService encrypts appointment times with one data key per tenant (ADR-042 §4,
OpenResilienceInitiative/ORISO-UserService#1880). The data keys are stored in the
database, wrapped by a **master key** that lives only in a Kubernetes Secret.

**Losing the master key loses every encrypted appointment.** A database backup
without the master key cannot be read. Treat the key like the age identity of the
database backups: one per environment, stored apart from the database and its
backups.

## Rules

- One master key per environment (Pre-Dev, Dev, Staging, Production). Never copy
  a key from one environment to another.
- Never put the key into Git, a values file, `secrets.yaml`, a ticket, Slack or a
  log. The chart only references the Secret by name.
- Only the UserService pod mounts the Secret. The chart does not restrict who else
  can read Secrets in the namespace. `get`, `list` and `watch` on Secrets all return
  the key, so check all three for every account that is not a cluster operator:

  ```bash
  for verb in get list watch; do
    printf '%s: ' "$verb"; kubectl auth can-i "$verb" secrets -n "$NAMESPACE" --as=<user>
  done
  ```

  Also check the dedicated Secret by name: namespace-wide checks can miss
  grants scoped through RBAC `resourceNames`.

  ```bash
  ACCOUNT='replace-with-user-or-system:serviceaccount:namespace:name'
  for verb in get list watch; do
    kubectl auth can-i "$verb" secrets/userservice-appointment-key \
      -n "$NAMESPACE" --as="$ACCOUNT"
  done
  ```

  Every answer must be `no`. Do not grant any of these verbs to support or CI accounts.
- Secrets must be encrypted at rest in the cluster's datastore (ADR-042 §4). On
  k3s check `k3s secrets-encrypt status` on a server node: `Encryption Status:
  Enabled`. If it is not, enable it before creating the key.
- Back the key up **separately** from the MariaDB backups (different storage,
  different access). A restore needs both: the database dump and this key.

## Create the key for an environment

Run on an operator machine with `kubectl` access to the environment's namespace.
The block runs in a subshell and stops at the first failure. It never overwrites
an existing key file and never replaces an existing Secret.

```bash
NAMESPACE=<namespace>
KEY_ID=$(date -u +%Y%m)          # e.g. 202612; at most 32 characters
(
  set -o errexit -o nounset -o noclobber
  umask 077
  if kubectl -n "$NAMESPACE" get secret userservice-appointment-key >/dev/null 2>&1; then
    echo "userservice-appointment-key exists already: see 'The Secret exists already'" >&2
    exit 1
  fi
  openssl rand -base64 32 > appointment-master-key   # noclobber: fails if the file exists
  kubectl -n "$NAMESPACE" create secret generic userservice-appointment-key \
    --from-file=master-key=appointment-master-key \
    --from-literal=master-key-id="$KEY_ID"
)
```

If the block stops at `openssl` because `appointment-master-key` exists, a
previous attempt left it behind. If no Secret exists yet, that file was never
used: delete it (see below) and run the block again.

### The Secret exists already

The Secret is the key UserService uses; a local file may be from a failed
retry. Do not create a new key. Back up the key **from the Secret**:

```bash
(
  set -o errexit -o pipefail -o noclobber
  umask 077
  kubectl -n "$NAMESPACE" get secret userservice-appointment-key \
    -o jsonpath='{.data.master-key}' | base64 -d > appointment-master-key
)
```

Remove any older local `appointment-master-key` first (see below), so that it
cannot be mistaken for the backup.

### Back up the key and check the backup

Store `appointment-master-key` and its id in the environment's key backup
(password manager vault or offline medium agreed with Operations, **not** the
MariaDB backup location). Then fetch the copy **from the backup** into
`appointment-master-key.check` and compare it with the Secret without printing
either value:

```bash
kubectl -n "$NAMESPACE" get secret userservice-appointment-key \
  -o jsonpath='{.data.master-key}' | base64 -d \
  | cmp -s - appointment-master-key.check && echo "backup matches" || echo "BACKUP DIFFERS"
```

Enable encryption only after `backup matches`. Then delete both local files:

```bash
for f in appointment-master-key appointment-master-key.check; do
  shred -u "$f" 2>/dev/null || rm -P "$f"
done
```

## Enable it in the chart

In the environment overlay:

```yaml
userService:
  appointmentEncryption:
    enabled: true
    existingSecret:
      name: userservice-appointment-key
```

`helm template` fails when `enabled` is true and no Secret name is given, so a pod
never starts without its key. UserService itself refuses to start with a missing
or malformed key.

## Check

```bash
kubectl -n "$NAMESPACE" get secret userservice-appointment-key -o jsonpath='{.data}' | jq 'keys'
# ["master-key","master-key-id"]   — never print the values
```

Before first activation, complete the reminder claim cutover and arrange the
one-time Recreate rollout that drains readers without a key. Confirm all
replicas can decrypt and restore the rolling strategy afterwards. Follow the
[three rollout steps](personal-reminder-claims.md).

After the rollout, the table `appointment_data_key` holds one row per tenant that
wrote an encrypted appointment; `wrapped_key` is binary and `master_key_id` equals
the id above.

## Restore

1. Restore the Secret from the key backup **before** UserService starts
   (same name, same `master-key` and `master-key-id`).
   A dump taken during master-key rotation can contain data keys under both IDs.
   Inspect `appointment_data_key.master_key_id` after importing the database,
   while UserService remains stopped. For a mixed-ID dump, restore the new key
   and ID as `master-key` / `master-key-id`, and the old key and ID as
   `previous-master-key` / `previous-master-key-id`, from their separate backups.
   Keep encryption enabled and ensure every stored ID has its matching key before
   starting UserService. If any key is missing, stop the restore; do not generate
   a replacement or disable encryption.
2. Restore the database (see `mariadb-isolated-restore.md`).
3. Start UserService. If it stops with "Appointment data keys do not open with
   the configured master key" or "…wrapped by a master key that is not configured",
   stop and verify all key IDs and key backups; a mixed-ID dump may need both pairs.

## Rotation

- Data keys rotate yearly on their own (`rotationPeriod`, default `P365D`).
- **On suspicion of a leak** set `userService.appointmentEncryption.rotateBefore`
  to the current UTC instant (e.g. `2026-12-07T10:00:00Z`) and roll out: the next
  daily run (04:00) gives every tenant a new data key. Remove the value once done.
- **Changing the master key** (new key and a new id), e.g. on suspicion that the
  master key itself leaked:
  Every replica writes new data keys under its current master key, and the daily
  run re-wraps old ones under it. A replica that does not know the new key cannot
  open those keys, so change it in three rollouts. Let each rollout finish on every
  replica before the next.
  1. Back up the new key apart from the database, as for the first key.
  2. In the same Secret set `previous-master-key` / `previous-master-key-id` to the
     **new** key and id. `master-key` / `master-key-id` stay the old ones. Roll out
     UserService. Nothing is written under the new key yet, but every replica can
     open it.
  3. Swap them: `master-key` / `master-key-id` become the new key, `previous-*` the
     old one. Roll out. Every replica, old or new, now opens keys under both, so new
     data keys and the re-wrap are safe during this rollout. UserService refuses to
     start if a stored data key belongs to neither id or does not open.
  4. The next daily run (04:00) re-wraps every data key under the new master key.
     The log line is `Appointment data keys re-wrapped under the current master key: <n>`.
     The data keys themselves do not change, so no appointment is re-encrypted.
  5. Check: `SELECT master_key_id, COUNT(*) FROM appointment_data_key GROUP BY master_key_id`
     shows only the new id.
  6. Remove the two `previous-*` keys from the Secret and roll out again. Old backups
     still need the old master key; keep its backup as long as those database backups.
  If the old master key may have leaked together with a database copy, also set
  `rotateBefore` (above) so the data keys themselves are replaced.

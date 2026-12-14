# Verify an encrypted MariaDB backup in an isolated restore

Use a completed `mariadb-*` output directory from [`backup_mariadb.py`](../scripts/backup_mariadb.py). Each application schema has its own `.sql.gz.age` file. Keep the writer’s `backup-receipt.json` with the encrypted archives. Take its expected SHA-256 from the trusted backup-writer log or custody record, independently of the copy being restored. Use the recovery identity from the agreed custody process. Keep the identity, archive contents and row data out of logs.

Start a fresh MariaDB instance compatible with the backup on an isolated host or container, with no network, no application clients and `event_scheduler=OFF`. Expose only a local socket to the restore process. Copy the archives into a private directory and use private encrypted scratch storage for decrypted files. The off-site destination, retention and cadence are tracked in [Helm #282](https://github.com/OpenResilienceInitiative/ORISO-Helm/issues/282).

## Authenticate every archive before importing any schema

Run in Bash with `backup_dir`, `identity_file`, `restore_work_root`, and `restore_socket` set to absolute paths in the isolated restore environment. Set `backup_script` to `scripts/backup_mariadb.py` from a reviewed Helm checkout and `receipt_sha256` to the expected digest from the writer. The verifier checks the receipt and the exact set of archives before any database command. Keep the copied backup directory private and unchanged throughout verification and restore.

For an older encrypted backup that predates the generated receipt, use its independently retained inventory and ciphertext checksums to do the same checks before import. A checksum list made from the files in the restore copy cannot establish its completeness.

```bash
set -euo pipefail
shopt -s nullglob
umask 077
: "${backup_dir:?}" "${identity_file:?}" "${restore_work_root:?}" "${restore_socket:?}"
: "${backup_script:?}" "${receipt_sha256:?}"

python3 "$backup_script" --verify-encrypted-receipt "$backup_dir" --receipt-sha256 "$receipt_sha256"

test -S "$restore_socket"
maria=(mariadb --no-defaults --protocol=socket --socket="$restore_socket" --user=root)
test "$("${maria[@]}" --batch --skip-column-names -e 'SELECT @@GLOBAL.event_scheduler')" = OFF
test "$("${maria[@]}" --batch --skip-column-names -e \
  "SELECT COUNT(*) FROM information_schema.SCHEMATA WHERE SCHEMA_NAME NOT IN \
    ('information_schema','mysql','performance_schema','sys')")" = 0

archives=("$backup_dir"/*.sql.gz.age)
test "${#archives[@]}" -gt 0
scratch=$(mktemp -d "$restore_work_root/mariadb-restore.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT

for archive in "${archives[@]}"; do
    test -f "$archive"
    test ! -L "$archive"
    name=${archive##*/}
    name=${name%.age}
    age --decrypt --identity "$identity_file" --output "$scratch/$name" "$archive"
    gzip -t -- "$scratch/$name"
done

for dump in "$scratch"/*.sql.gz; do
    gzip -cd -- "$dump" | "${maria[@]}"
done
```

The first loop checks the complete ciphertext and the gzip stream for every schema before the second loop can change the instance. Discard the disposable instance after an import failure and start the next attempt with an empty one.

## Restore into a live environment: appointment data (ADR-042)

This applies when a dump is restored into an environment that UserService serves again, not to
the isolated verification above. A backup can still hold appointment rows that the UserService
retention job (OpenResilienceInitiative/ORISO-UserService#1880) has deleted since.

1. Determine whether the backup contains encrypted appointment data. For encrypted backups,
   restore the appointment encryption master key Secret before UserService starts
   ([appointment-encryption-master-key.md](appointment-encryption-master-key.md)): same name,
   same `master-key` and `master-key-id` as when the dump was written. Backups taken
   during master-key rotation may need both key pairs: follow the mixed-ID restore
   instructions in that runbook and check stored IDs after import, before starting UserService.
   A confirmed unencrypted backup from an installation that never enabled appointment
   encryption does not require an appointment key Secret or a key-ID check. Do not
   discard an existing installation's keys or disable encryption to bypass a restore failure.
   If the backup's encryption state is unknown, stop and establish it before startup.
2. Keep UserService scaled to 0 while the schemas are imported. Close ingress and block
   internal application traffic to UserService for the entire restore, on both the dry-run
   and already-accepted-counts paths. Keep that isolation even when the pod becomes Ready;
   opening ingress is not the only way applications can reach the Service. Restore access
   only after the final acceptance gate in step 5.
3. Check `userService.appointmentRetention.dryRun` for the environment. While it is `true` (the
   chart default until the Dev dry run is accepted), the start-up run only counts and deletes
   nothing: past rows from the dump stay readable. If accepted counts are missing, keep
   ingress closed and block all other application traffic to UserService, keep `dryRun: true`,
   and start one UserService replica to obtain the start-up per-table counts. Record the
   `Appointment retention (start-up)` log marked `dry run`, then scale UserService back to 0.
   Obtain approval of those counts and enable real retention in the persistent environment
   values before proceeding. Do not switch dry run off merely to complete a restore.
   If acceptance is pending, leave UserService at 0 and traffic blocked. If counts were
   already accepted, proceed with the approved non-dry-run configuration.
4. Start UserService. Its start-up run of the appointment retention deletes the rows that are past
   their period **before** the pod reports ready, so no request sees them. Every replica runs it
   before it reports ready, so no scaling down is needed.
5. Check the UserService log for one line `Appointment retention (start-up): … per table {…}`.
   It names counts only and must not say `dry run`. This check applies to the final
   deletion-enabled startup, not the preliminary dry-run review. Restore traffic only
   after retention has completed, readiness passes and the restore checks are accepted.

## Record acceptance

- Record the backup run, writer receipt SHA-256, ciphertext checksums, MariaDB version, start and finish times, and expected and restored schema inventories.
- Compare agreed application invariants with the backup receipt, such as row counts or deterministic hashes. Record pass or fail without exporting application content.
- Each schema has its own single-transaction dump. If the application needs a shared snapshot across schemas, verify those invariants explicitly.
- Keep the scheduled backup and approved application-data restore results in [Helm #533](https://github.com/OpenResilienceInitiative/ORISO-Helm/issues/533). The [synthetic MariaDB 11.0.6 rehearsal](https://github.com/OpenResilienceInitiative/ORISO-Helm/actions/runs/44684825809) provides a separate reference for the encrypted backup format.

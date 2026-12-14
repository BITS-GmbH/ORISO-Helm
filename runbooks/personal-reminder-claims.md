# Upgrade personal appointment reminder delivery

Keep the normal rolling strategy for UserService. Two separate rollouts allow
the new schedulers to replace the plaintext delivery markers while preserving
push, email and inbox deduplication (ORISO-UserService#1844, #1923).

1. In each environment, pin the **current** statistics HMAC secret value as
   `hmac-key` in a dedicated, backed-up Secret. Copy the exact bytes through
   the environment's secret manager without printing them. Set
   `userService.personalReminders.existingSecret.name` to its name. The key
   already identifies inbox entries, so generating a fresh value here changes
   the identities of existing deliveries.
2. Roll out the claims-aware UserService image with
   `userService.personalReminders.opaqueClaims=false` and appointment
   encryption off. It reads both formats, records both for new deliveries
   and preserves legacy markers. The preceding image can still process the
   same rows during this upgrade. Keep the statistics secret stable until
   every running scheduler uses the pinned reminder key.
3. Wait for the deployment to finish. Verify by image digest that **every**
   old scheduler has stopped, including terminating pods and any separately
   managed replicas. Allow in-flight deliveries to finish. Then set
   `userService.personalReminders.opaqueClaims=true` in a second rollout.
   All replicas now understand the opaque claims. Once that rollout is
   complete and a full scheduler scan succeeds, require a zero count:

   ```sql
   SELECT COUNT(*) FROM personal_reminder
   WHERE push_start IS NOT NULL OR mail_start IS NOT NULL;
   ```

After activation, roll forward with a claims-aware image. A Helm or image
rollback to a scheduler that only understands legacy markers can resend push
and email until the original appointments start. Appointment encryption may
be enabled in a **third rollout** after the zero count. The chart accepts both
switches together to support an already encrypted release. It cannot verify
previous deployment history or the state of running replicas. On an initial
migration, enabling both in one rollout bypasses the drain and scrub checks.

Schedule a maintenance window for that third rollout. Leave
`userService.appointmentEncryption.readersReady=false`. The chart selects
`Recreate` for UserService so the Deployment stops its old pods before starting
the encrypted writers. Gracefully drain HTTP requests, background jobs and
any separately managed processes that cannot decrypt. Confirm that every
serving and scheduled replica now reads encrypted rows, then set
`userService.appointmentEncryption.readersReady=true` immediately. This
changes only the Deployment strategy and restores ordinary rolling updates.
Until that confirmation, further UserService updates also use `Recreate`.
Setting the confirmation at first activation bypasses this protection. Once
fields have been encrypted, keep encryption enabled and use a version that
can decrypt them. See the [master key runbook](appointment-encryption-master-key.md).

If field encryption is already on, keep it on. Gracefully stop and drain every
legacy scheduler, then start the
claims-aware release directly in opaque mode with the pinned key.

The statistics secret may rotate independently after all schedulers use the
pinned key. Retain the reminder key independently across upgrades and
restores. Rotating that key itself changes existing feed and delivery
identities and requires a separate migration. Database backups taken before
the scrub retain plaintext markers until their normal expiry.

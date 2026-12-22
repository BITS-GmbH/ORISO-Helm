# Media scanner (fail-closed media downloads)

Part of epic ORISO-Admin#366 phase 2, issue #283, decision ADR-019.

A client only receives a media file after matrix-content-scanner has cleared it.
Everything below is **off by default**: an untouched chart deploys no scanner,
adds no route, and points no client anywhere. Turning it on is a deliberate,
per-environment act.

## What it deploys

With `mediaScanner.enabled: true`:

| Object | Purpose |
| --- | --- |
| `Deployment/media-scanner` | matrix-content-scanner plus a ClamAV sidecar |
| `Service/media-scanner` | ClusterIP `:8080` |
| `ConfigMap/media-scanner-config` | scanner config plus the scan scripts |
| `Ingress/media-scanner-ingress` | `/_matrix/media_proxy` → scanner |
| `Ingress/media-scanner-direct-media-block-ingress` | 403 on the unscanned route |

and `VITE_MEDIA_SCANNER_URL` in the frontend configmap, so clients know where
the scanner lives. While the scanner is off that value is the empty string.

## Dev intake scanner for UserService

The Dev overlay also sets `userService.uploadScanner.enabled`. This adds a
separate ClamAV process beside each UserService replica. It checks counsellor
pictures and, with the matching UserService build, files sent through the
legacy multipart endpoint before storage. The existing Matrix download gate
remains independent. The sidecar never receives encryption keys from the
browser. It cannot inspect the content of a direct encrypted Matrix upload.

The chart default, Pre-Dev and production keep this sidecar off. For Dev,
check the **actual** values supplied to the release. The cluster may have a
separate values file. Account for the extra scanner on every replica plus the
temporary rolling-update replica. Budget 1 GiB requested and 3 GiB maximum
per scanner, 1 GiB ephemeral space for signatures, 32 MiB for update logs
and 256 MiB of memory-backed temporary storage. The Dev download scanner's
memory ceiling also rises to 3 GiB. Observe memory and signature freshness
across a real update before expanding the rollout.

1. Confirm room for the surge, image access, the restricted execution context
   and outbound signature updates. Use the already pinned ClamAV image for
   both the seed step and the scanner. No new application secret is needed.
2. Roll out the sidecar **before** the matching UserService change. It listens
   only on the replica's loopback interface. The local service port, timeout
   and opt-in are injected into the app. No port is published. The scanner
   starts with a copy of the bundled signatures, then freshclam updates them.
3. Check that the normal app remains ready during warm-up. Only scan-dependent
   requests should report that scanning is unavailable. Confirm the scanner
   is answering and signatures are current before accepting uploads.
4. Test a synthetic picture and an allowed attachment. Verify the approved
   benign scanner fixture and outage cases in an isolated test stack. A
   blocked scan must not create a message or stored file via UserService.
5. For rollback, keep both scan gates available. Disabling the sidecar removes
   the local scanner, its volumes and environment settings. The new server
   then refuses affected uploads until a healthy scanner is restored. Never
   route rejected requests to an unchecked path.

Run `python3 tests/render_userservice_upload_scanner_test.py` for overlay
checks. With the pinned image already available, run
`python3 tests/userservice_upload_scanner_smoke.py` for the offline Docker
check. It disables updates only in the isolated container and checks the
actual loopback listener with a PDF, DOCX and the standard harmless scanner
test file. It cannot confirm live signature updates or Dev capacity.

## The fail-closed contract

The scan script exits non-zero for every outcome that is not a clean file, and
the scanner then simply does not release it — the file stays in the media
repository, undownloadable.

| Exit | Meaning | Cached? |
| --- | --- | --- |
| 0 | clean | yes |
| 1 | the file was rejected (infected, unsafe imagery) | yes |
| 2 | the check could not be performed (clamd down, timeout, garbled reply) | **no** |

Separating 1 from 2 matters: a signature-update outage or a restarting clamd
must not pin a perfectly clean file to "blocked" for the whole cache TTL. Both
still block right now — only the memory of the verdict differs.

Two further edges are closed on purpose:

- **No fallback backend.** If the scanner is down or scaled to zero, the edge
  answers 5xx. There is no rule that quietly sends the request to Synapse.
- **No unscanned route.** `blockDirectMediaAccess` (default `true`) answers 403
  on `/_matrix/media/{v3,r0,v1}/{download,thumbnail}` and
  `/_matrix/client/v1/media/{download,thumbnail}`. The ingress-nginx denylist
  covers IPv4 and IPv6 and returns the controller's HTML 403 response. Uploads
  stay open so the scanner can fetch each file for inspection.

One consequence deserves its own sentence: `allowedMimeTypes` is enforced on
the download path, so it retroactively applies to media that was uploaded
before the scanner existed. The default list is the four image formats the
product lets users upload; any PDF, audio, or video file already sitting in
the media repository becomes undownloadable the moment the scanner is
enabled. That is the intended fail-closed behaviour — if an environment holds
legitimate pre-scanner media in other formats, widen the list deliberately
before flipping `enabled`.

## Enabling it (ClamAV only)

1. Create the request secret out-of-band. It derives the key pair the scanner
   uses to decrypt Olm-encrypted POST bodies, i.e. the encrypted-media path
   where the client forwards its file keys (ORISO-Frontend#1072). Exactly 32
   random bytes, base64-encoded:

   ```sh
   kubectl -n <namespace> create secret generic media-scanner-request-secret \
     --from-literal=request-secret="$(head -c 32 /dev/urandom | base64)"
   ```

2. Point the chart at it and switch the scanner on:

   ```yaml
   mediaScanner:
     enabled: true
     requestSecret:
       existingSecret: media-scanner-request-secret
   ```

   The chart refuses to render without that reference rather than inventing a
   secret or accepting one from a values file.

3. Roll out:

   ```bash
   helm upgrade --install caritas ./ -n caritas --create-namespace \
     --wait-for-jobs --timeout 15m \
     -f values.yaml -f secrets.yaml
   ```

   Then verify:
   - `GET https://<domain>/_matrix/media_proxy/unstable/public_key` returns a key
   - an EICAR test file is blocked by ClamAV, not by the MIME allowlist. Follow
     step 5 of the operator checklist below (EICAR inside a DOCX, reason
     `MCS_MEDIA_NOT_CLEAN`, a `clamav: ... FOUND -> block` log line); a plain
     `eicar.com` is rejected by the allowlist first and proves nothing
   - with the scanner scaled to zero, media downloads fail — no silent
     direct-Synapse bypass
   - `GET https://<domain>/_matrix/media/v3/download/...` answers 403

Set `blockDirectMediaAccess: false` only while a client that does not yet speak
the scanner protocol is still in the field, and treat that as a temporary,
noted exception — it reopens the bypass.

## Enabling the AI image check

The vision check sends chat images — potentially from minors, potentially
intimate — to an external provider. It is therefore gated twice, and the chart
enforces both gates by refusing to render:

- `aiCheck.subProcessorAgreementSigned: true` — a signed zero-retention
  KDG/AVV sub-processor agreement is on record and the provider is listed in the
  sub-processor documentation (ORISO-Admin#734).
- `aiCheck.existingSecret` — the API key exists as a referenced secret under the
  key `api-key`. There is no inline key path.

```yaml
mediaScanner:
  aiCheck:
    enabled: true
    subProcessorAgreementSigned: true
    existingSecret: media-scanner-ai-key
```

On provider outage, timeout, non-2xx, or any answer that is not an explicit
`SAFE`, the file is quarantined. `ai-check.py` is the single integration point:
swapping it for a self-hosted model changes nothing else in the pipeline.

## Image pins

Both images are pinned by digest, because a rebuilt `latest` in the media path
would change what judges user files without any review.

| Image | Tag equivalent |
| --- | --- |
| `docker.io/vectorim/matrix-content-scanner` | `v1.3.0` |
| `docker.io/clamav/clamav` | `1.5.4` |

When bumping the scanner pin, re-validate `config.yaml` against that release's
`config.sample.yaml` — the upstream schema changes between releases (`server`
became `web`, the Olm pickle settings became `crypto.request_secret_path`).

## Resources

ClamAV needs roughly 1–2 GiB and about a minute to load its signature database.
Until clamd answers, the pod stays out of the service, so downloads fail at the
edge rather than bypassing the scan. The defaults in `values.yaml.default`
(scanner 100m/256Mi request, 512Mi limit; ClamAV 200m/1Gi request, 1 CPU/2Gi
limit) are the floor for that, not a comfortable margin: do not lower the
ClamAV memory limit below 2Gi, or clamd is OOM-killed while it reloads
signatures and every download blocks. A reload of the pinned image under a 2g
limit peaked at about 1.86 GiB without freshclam running; in the pod, freshclam
test-loads each update at the same time. Watch for `OOMKilled` on the `clamav`
container after the daily update and raise the limit if it shows up
(follow-up in ORISO-Helm#672). If clamd dies, the liveness probe restarts the
container.

## Signature updates

The ClamAV image carries the signature database it was built with (the
pinned 1.5.4 digest: `daily` from August 2026). On start, `/init-unprivileged`
launches `freshclam` as a daemon against `database.clamav.net` with
`FRESHCLAM_CHECKS` (image default: 1 check a day; the chart does not change it)
and clamd reloads after each update. The first check runs at start, so a
restarted pod is current within minutes when egress works.

- **Egress:** the pod needs outbound HTTPS to `database.clamav.net`. Without it
  clamd still starts and scans, but only with the baked-in signatures, which
  get older with every day. Check after a rollout:
  `kubectl -n <namespace> logs deploy/media-scanner -c clamav | grep -i -E "freshclam|daily"`
  should show a recent `daily` version, not only the build date.
- **Image bumps:** also bump the `clamav/clamav` digest at least once a month
  (new engine, fresher baked-in database). Every bump runs through the EICAR
  proof below in CI before it can merge.
- **Rate limits:** the ClamAV CDN blocks clients that update too often. Keep
  one replica per environment unless there is a measured need, and do not
  restart the pod in a loop.

## Operator checklist (Dev)

Nothing in this chart rolls out on its own. For each environment:

1. Secret `media-scanner-request-secret` exists in the release namespace (see
   "Enabling it").
2. Switch the scanner on in the values that deploy actually loads. With the
   overlays, `values-dev.yaml` turns it on, and Pre-Dev inherits that because
   `values-pre-dev.yaml` is layered on top of `values-dev.yaml`. Live Dev's
   `helm deploy.txt` loads no overlay, only the hand-kept `values.yaml`: there,
   set `mediaScanner.enabled: true` and the request secret (step 2 of
   "Enabling it") in that file instead of upgrading with `values-dev.yaml`.
3. `kubectl -n <namespace> get pods -l app=media-scanner`: both containers
   ready. If `content-scanner` restarts with `can't open '/data/config.yaml'`,
   the chart predates ORISO-Helm#672; upgrade it.
4. `GET https://<domain>/_matrix/media_proxy/unstable/public_key` returns a key.
5. In a chat, attach a DOCX that contains the EICAR test file as a separate
   part (as the CI test does): it must never open for the other side, and a
   clean PDF opens. Then confirm it was ClamAV that stopped it: the blocked
   request answers 403 with reason `MCS_MEDIA_NOT_CLEAN` (not
   `MCS_MIME_TYPE_FORBIDDEN`), and
   `kubectl -n <namespace> logs deploy/media-scanner -c content-scanner`
   shows `clamav: ... FOUND -> block` for that request. Do not use a plain `eicar.com` or a zip:
   the Dev MIME allowlist rejects them (`text/plain`, `application/zip`)
   before ClamAV runs, so they look blocked even
   when virus scanning is broken. EICAR typed as text into a Word document is
   not detected by ClamAV either.
6. Scale the deployment to zero: attachments stop opening (no bypass). Scale
   back to one.

## Guard

`tests/render_media_scanner_test.py` renders the chart and asserts the four
promises above: off by default, pinned by digest, secrets by reference only, and
fail-closed routing including the AI gate. Run it with `python3` from the chart
root; it needs `helm` and PyYAML.

`tests/media_scanner_eicar_test.py` is the runtime proof (ORISO-Helm#672). It
renders the chart with `values-dev.yaml`, starts the pinned scanner and ClamAV
images with Docker under the rendered pod's users, capabilities, read-only
root filesystem and memory limits (only Synapse is replaced by a local
stand-in, and ClamAV uses its baked-in signatures without updating), and requests encrypted attachments the way the Frontend does:

- a clean PDF and a clean DOCX are released unchanged;
- a DOCX carrying the EICAR test string is blocked with `MCS_MEDIA_NOT_CLEAN`,
  and the log shows ClamAV found it (not the MIME allowlist);
- with ClamAV stopped, a clean file is blocked (fail-closed);
- after ClamAV is back, the same file is released (the outage is not cached).

CI runs it on every pull request; locally run
`python3 tests/media_scanner_eicar_test.py` (needs Docker, `helm`, `openssl`
and PyYAML; about a minute). It never touches a cluster.

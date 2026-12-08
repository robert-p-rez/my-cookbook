# Deployment operations

`hermes` is the release branch. Pushing to it runs
`.github/workflows/cookbook.yml`: the upload-service suite, `pytest deploy`, a
strict `mkdocs build` inside the site image, the upload API image, and
`deploy/smoke.sh`, which runs both containers together on an isolated network
and checks the proxied API, the served revision and the fail-closed admin
route. A pull request into `hermes` runs the same checks but never deploys.

Production releases by outbound pull. GitHub only ever runs the checks; it
holds no host credential and cannot reach `10.0.0.6`. On that host,
`cookbook-cd.timer` runs the installed `worker.py`, which:

1. reads `git ls-remote` for `refs/heads/hermes` and stops if that commit is
   already live;
2. asks the public Actions API for the newest push run of the workflow at that
   exact commit and continues only on an exact match that is green;
3. fetches the branch into its own bare repository and exports the build inputs
   from `git ls-tree`/`cat-file` (no working tree, no hooks, no fetched
   scripts), refusing any revision that is not descended from `state/floor`
   and `state/deployed.json`;
4. builds both images, labels them with the revision and smoke-tests the pair
   before touching production;
5. revalidates the ref and the authorizing run, then rewrites only the two
   `image` pins in `/opt/desktop-services/compose.yaml` — staged, revalidated
   with `docker compose config --quiet`, and swapped atomically — and runs
   `docker compose up -d --no-deps --no-build --pull never --wait` for the two
   cookbook services only. `cloudflared` and the rest of the stack are not
   touched.

State lives in `/var/lib/cookbook-cd`: `floor` (reviewed bootstrap SHA),
`deployed.json`, `pending.json`, `previous.json`. A failed cutover restores the
previous pins and the previous containers and leaves `pending.json` in place
until a clean run clears it.

## Install or repair

Run this in the WSL distro of `10.0.0.6` (`wsl -d FedoraLinux-44 -u root`), from
a **reviewed checkout** on the Bazzite box (`~/git/my-cookbook`, branch
`hermes`). Stage the four files on the Windows `E:` share first — the host sees
it at `/mnt/e`, and copying through the share keeps the bytes verifiable:

```bash
# on the Bazzite desktop, from the reviewed checkout
mkdir -p /var/mnt/windows-media-e/cookbook-cd-install
install -m 644 deploy/worker.py deploy/smoke.sh \
    deploy/cookbook-cd.service deploy/cookbook-cd.timer \
    /var/mnt/windows-media-e/cookbook-cd-install/
git rev-parse HEAD:deploy/worker.py HEAD:deploy/smoke.sh \
    HEAD:deploy/cookbook-cd.service HEAD:deploy/cookbook-cd.timer
printf '%s\n' "$(git rev-parse HEAD)"        # the SHA to record below
```

Then on the host, verify each staged file against its blob hash from that
commit and install it:

```bash
cd /mnt/e/docker/git/my-cookbook            # for `git hash-object`
sha1=$(git hash-object /mnt/e/cookbook-cd-install/worker.py)
test "$sha1" = <blob hash from `git rev-parse HEAD:deploy/worker.py`>
install -d -m 755 /usr/local/lib/cookbook-cd
install -m 755 /mnt/e/cookbook-cd-install/worker.py /usr/local/lib/cookbook-cd/
install -m 755 /mnt/e/cookbook-cd-install/smoke.sh  /usr/local/lib/cookbook-cd/
install -m 644 /mnt/e/cookbook-cd-install/cookbook-cd.service /etc/systemd/system/
install -m 644 /mnt/e/cookbook-cd-install/cookbook-cd.timer   /etc/systemd/system/
install -d -m 700 /var/lib/cookbook-cd
printf '%s\n' <reviewed commit> > /var/lib/cookbook-cd/floor
systemd-analyze verify /etc/systemd/system/cookbook-cd.service
systemctl daemon-reload
systemctl enable --now cookbook-cd.timer
```

On the host, `git` in `/mnt/e/docker/git/my-cookbook` may refuse with
`dubious ownership` — pass `-c safe.directory=/mnt/e/docker/git/my-cookbook`
rather than writing a global git config. That share path is the Windows
checkout, which is a **separate clone** from `~/git/my-cookbook` and may sit on
an older commit, so read the reviewed files from this session's checkout, not
from it.

`floor` must hold one reviewed full commit SHA that is an ancestor of the
branch tip; it is the floor that stops the worker from ever deploying older
history. Never install the worker from the revision it will fetch — copy it
from a reviewed checkout and check the blob hash.

## Verify a release

```bash
git ls-remote origin refs/heads/hermes          # intended revision
systemctl list-timers cookbook-cd.timer         # next poll
journalctl -u cookbook-cd.service -n 30         # outcome
cat /var/lib/cookbook-cd/deployed.json          # SHA, image IDs, run
curl -s https://cook.perezdev.com/ | grep -o 'Build <code>[^<]*'  # live revision
```

The footer hash must equal the first 12 characters of the released SHA, and
`docker inspect -f '{{.Image}}' my-cookbook cookbook-upload-api` must equal the
recorded image IDs. A green CI run alone means nothing shipped.

## Pause, roll back, retire

- Pause: `systemctl disable --now cookbook-cd.timer`. No further release is
  picked up; nothing already running is affected.
- Force a check now: `systemctl start cookbook-cd.service`.
- Roll back: `systemctl stop cookbook-cd.timer`, edit the two `image` pins (or
  copy `previous.json`) back to the IDs in `/var/lib/cookbook-cd/previous.json`,
  then `docker compose -f /opt/desktop-services/compose.yaml up -d --no-deps
  --no-build --pull never my-cookbook upload-api`. While the timer is off, the
  worker will not fight the manual pin. Retire the worker by disabling the
  timer and deleting the units, `worker.py`, `smoke.sh` and
  `/var/lib/cookbook-cd`.
- A stuck release: if `pending.json` exists, the last cutover did not finish —
  inspect `journalctl -u cookbook-cd.service` before clearing it, and check
  which pins the live containers report.
- Disk: every release leaves the previous image untagged on the host. It is the
  rollback target recorded in `previous.json`, so `docker image prune` on that
  host deletes your way back — run it only once a release has proven itself.

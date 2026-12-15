# my-cookbook

MkDocs cookbook site for `https://cook.perezdev.com`, with a
production container image and a Docker Compose deploy target.

## Local development

Run the live-reload dev server in Docker:

```bash
docker compose -f compose.dev.yml up --build
```

Then open `http://localhost:8789`.

## Tests

```bash
python -m pytest upload_service/tests deploy   # upload API, queue worker, deploy worker
node --test tests/uploads.test.cjs             # review UI
```

The test environment needs `pytest`, `httpx`, and `upload_service/requirements.txt`;
the Node tests have no package dependencies. No test reaches a provider API or holds a key.

The browser suite builds the strict MkDocs site, opens it against a temporary
loopback API, submits real files, and checks the stored manifests. CI runs
Chromium; to include Firefox and WebKit locally:

```bash
python -m pip install -r requirements.txt -r upload_service/requirements.txt -r tests/browser/requirements.txt httpx
python -m playwright install --with-deps chromium firefox webkit
python -m pytest -q tests/browser --browser chromium --browser firefox --browser webkit
```

Only Chromium runs the bandwidth-shaped test. To exercise the full ten-minute
retry window with the form left open, run `COOKBOOK_TEST_RATE_WINDOW=600 python -m pytest -q tests/browser -k retry_after_rate`.

## Cooking from a recipe

Tap an ingredient to check it off. Progress stays in that browser tab for that
recipe, including after a refresh. **Reset checklist** clears it for next time.
Use **Method** to jump to the steps or **Print recipe** for just the open page;
check marks and buttons stay off the printout. When a recipe includes cooking
times or a yield, they appear below its title, including without JavaScript.

## Sending a recipe

Paste a recipe link, choose pages in several batches, drop files on the picker,
or paste a screenshot while focused in the form. A readable link can fill in
the recipe name; you can edit it. The name is optional — leave it blank and the
card’s own name is used, with the reviewer able to name it too. Check the listed
pages and remove any you don’t want. Nothing is sent until you choose
**Send for review**. The progress
bar tracks transfer, not approval. Wait for the receipt before closing the tab.
If the server refuses the upload, you can correct it in the same tab without
reselecting the other pages. Reloading the page discards the selection.

## Production container

The app does not run its own `cloudflared` container. Instead, it attaches to
the external Docker network named `perezdev_proxy`, where the Cloudflare/proxy
connector reaches it.

No Cloudflare token, Access AUD, or team-domain variables are required in this
app's `.env` file. Keep that configuration in your existing proxy stack and in
the Cloudflare dashboard.

If you still want a local `.env` placeholder, copy the template:

```bash
cp .env.example .env
```

Create the external Docker network once if your proxy stack has not already
created it:

```bash
docker network create perezdev_proxy
```

In the existing Cloudflare/proxy stack, route the public hostname to this app:

- Hostname: `cook.perezdev.com`
- Type: `HTTP`
- Service URL: `http://my-cookbook:8789`

Then create a Cloudflare Access self-hosted application for the private upload
surface:

- Application domain: `cook.perezdev.com`
- Protected paths:
  - `/submit*`
  - `/admin/*`
  - `/api/*`
- Policy: allow only the emails, groups, or identity provider rules that should
  submit and review uploads.

Then build and start the site:

```bash
docker compose up --build -d
```

Open `https://cook.perezdev.com` after the proxy route is active.
The production service is intentionally not published on a host port.
`my-cookbook:8789` is only reachable by containers on `perezdev_proxy`.

The production image:

- builds the MkDocs site during `docker build`
- fails the build on MkDocs warnings via `--strict`
- serves the generated static files through unprivileged Nginx

`ALLOWED_ORIGIN` must match the hostname the site is actually served on. The
upload API rejects any request whose `Origin` header differs, so a stale value
here breaks the public submit form with `403 Request origin is not allowed`.

## Where this actually runs

Two independent copies exist. They are not linked, and neither deploys the
other.

**Public site — `10.0.0.6` (Windows host, Docker in its Fedora WSL distro).**
Compose project `desktop-services` on `perezdev_proxy`, running three services:
`my-cookbook`, `cookbook-upload-api`, and the `cloudflared` connector that
serves `cook.perezdev.com`. That stack pins both app images **by digest** with
`pull_policy: never` and sets the Arcane labels
`com.getarcaneapp.arcane.updater: 'false'` and `update-check: 'false'`.
The cookbook deployment worker replaces these pins, not Arcane. The tunnel is token-based with
its ingress managed in the Cloudflare dashboard, so there is no local ingress
file to read.

**This checkout — the Bazzite desktop (`10.0.0.44`).** The repository lives on
the Windows host's `E:` share, mounted here at
`/var/mnt/windows-media-e/docker/git/my-cookbook`, and runs from this path:

```bash
GIT_COMMIT=$(git rev-parse --short HEAD) \
  docker compose -f compose.yml -f compose.localtest.yml up -d --build
```

`compose.localtest.yml` is gitignored and publishes Nginx on `8789` so a
browser on the LAN can reach it. Production publishes no host port.

Editing a file locally does **not** change the public site. Push to `hermes`
to release: GitHub Actions runs the tests, builds the site with strict MkDocs,
builds the upload API, and exercises both containers together. Pull requests
into `hermes` run the same checks but cannot deploy. On `10.0.0.6`,
`cookbook-cd.timer` looks for a successful push run at the current branch tip,
builds that revision, smoke-tests the two local images before cutover, and
recreates only the cookbook services. There is no inbound CI connection and no
production credential in Actions. See `deploy/README.md` for inspecting,
pausing and recovering a release.

## Recommended hardening

- Keep inbound port `8789` closed at the firewall; the proxy reaches the
  container over the external Docker network.
- Port `8789` is not one of Cloudflare's default HTTP proxy ports. Use the
  proxy service URL above rather than pointing a proxied DNS record directly to
  `:8789`.

## Automatic recipe Markdown (optional)

Set `OPENROUTER_API_KEY` on **upload-api only** and recreate that service with the new image. With the repository Compose file, use a private, untracked `.env` (mode `0600`); on the deployed stack, configure the service environment there instead. Set a credit limit on a **dedicated OpenRouter key** before enabling this on a public submission form. Every accepted submission can incur charges. `OPENROUTER_MODEL` overrides the default `google/gemini-3.5-flash`; choose a model that understands images and files. No key is needed to submit or use the existing review queue.

With the key configured, sending a new submission is the only user action. The upload API saves the originals, returns its receipt, and processes the submission in the background. Old submissions are **not** automatically sent to an external service when a key is added. The generated file lives at `$UPLOAD_ROOT/<submission-id>/generation/recipe.md` in the private upload volume. Download it from the submission in `/admin/uploads/`, or open **Preview draft** there for a script-free reading view. Generation itself still does **not** commit to Git.

The parser also writes a one-sentence description based on the ingredients and method in the same request. It appears in the private review queue and under the recipe title in the draft and published page. Missing, unsafe or overlong descriptions (more than 180 characters) are omitted without discarding the recipe.

Publishing from the review page commits the draft, its category index link, and the updated recipe count as one commit on `hermes` through GitHub's API. Configure `GITHUB_TOKEN` (fine-grained, Contents: Read and write on `robert-p-rez/my-cookbook`) and optionally `PUBLISH_ADMIN_EMAIL` on **upload-api only**. The Publish button appears only for that owner identity; other admins can still preview and download. Without the token the page shows a hint instead of an enabled Publish button. After the commit, CI builds it and the deploy worker releases it in a few minutes.

Jobs survive restarts. Temporary failures retry automatically (up to three attempts); an unreadable or unsupported recipe can fail without producing a file. Originals remain available in the admin queue. Removing a source file invalidates its generated Markdown; deleting a submission or denying its submitter removes the local originals and derivative, not content already sent to an external provider. To stop new conversions, remove the key and recreate the upload API.

## Recipe submissions

Submitting is public; reviewing is private. The two surfaces are separate, and
the split is enforced in the API, not only in the Cloudflare dashboard.

Public — no sign-in, for anyone with the link:

- Send recipe material at `https://cook.perezdev.com/submit/`: photos of a card
  or clipping, a PDF (a browser print-to-PDF of a recipe page works), a link,
  or any combination. At least one file or a link is required.
- `GET /api/health`, `POST /api/submissions`.
- Writes are checked against `Origin` (so another site cannot post through a
  visitor's browser) and rate limited per client, 5 submissions per 10 minutes
  by default (`SUBMISSIONS_PER_WINDOW`, `RATE_LIMIT_WINDOW_SECONDS`).

Admin — requires Cloudflare Access, fail-closed:

- Review and delete submissions at `https://cook.perezdev.com/admin/uploads/`.
- `GET /admin/api/session`, `GET|DELETE /admin/api/submissions/...`.
- The admin API deliberately sits under `/admin/` rather than `/api/`, so the
  Access rule that already protects the review page covers it too — one prefix
  to protect, nothing extra to remember in the dashboard.
- These routes demand the `cf-access-authenticated-user-email` header and
  reject anything without it. There is no fallback identity, so traffic that
  somehow bypasses Access is refused rather than trusted.
- Cloudflare Access should cover `/admin/*` only. `/submit*` and
  `/api/submissions` must stay outside it, or a login reappears in front of
  public submission. (If you do gate submission, gate it deliberately — see
  below.)

Other details:

- Uploaded files and manifests live in private storage and are never served
  directly by Nginx: the named volume `my-cookbook_cookbook-uploads` here, and
  the bind mount `/opt/desktop-services/data/cookbook-uploads` on `10.0.0.6`.
- `ALLOWED_ORIGIN` accepts a comma-separated list, for the public hostname and
  any LAN portal (default `https://cook.perezdev.com,https://cookbook.home.arpa`).
- The upload API sniffs content rather than trusting the client's
  `Content-Type`, and accepts JPEG, PNG, WebP, and PDF. Limits: 20 files per
  submission, 15 MB per image, 25 MB per PDF, 90 MB per batch — the batch limit
  stays under Cloudflare's 100 MB request limit on Free and Pro plans. PDFs are
  parsed with `pypdf`, so a file that will not open is rejected, and are capped
  at 100 pages.
- PDFs are handed back to the reviewer inline and `sandbox`-ed with a CSP plus
  `nosniff`, so an uploaded document cannot act as a same-origin page even
  though it is served from the site's own origin.
- Delete each submission from the review page after its recipe has been added
  to the cookbook.

### Restricting who can submit

Open by default: anyone with the link can send material. Three modes, set on
the upload-api service:

- **Open** (default) — anyone with the link.
- **Validated** — `SUBMIT_REQUIRES_IDENTITY=true`. The caller must have
  confirmed an address with Cloudflare Access first. Anyone who does can
  submit; nobody needs pre-approval.
- **Invite-only** — `SUBMITTER_ALLOWLIST=gabby@example.com,aunt@example.com`.
  Only those addresses, still failing closed on a missing identity.

Validated mode is the recommended one, and it is deliberately paired with
attribution and revocation rather than pre-screening:

1. **Cloudflare Access application** for `cook.perezdev.com` covering
   `/submit*` **only**, policy Allow with **One-time PIN**, session duration
   long (a month or more). Keep it separate from `/admin/*` — merging them means
   every relative who can submit can also delete things. Do **not** include
   `/api/*` or `/s/*`: the API is what a personal link talks to, and putting it
   behind Access would make those links prompt for a sign-in again.
2. **`SUBMIT_REQUIRES_IDENTITY=true`** in the service.

#### Personal links

The first time someone gets through Cloudflare, the form hands them a personal
link of the form `https://cook.perezdev.com/s/<guid>`, with a **Copy my link**
button and a draggable link for the bookmarks bar. That path is deliberately
outside the Access application, so opening it needs no Cloudflare round-trip: it
plants the GUID cookie and the page knows who they are.

The link is a bearer credential — anyone holding it is treated as that person —
so treat it like a spare key. Revoke it by denying them on the review page,
which also deletes what they sent.

Attribution is the point of the validated mode. Everyone who confirms an
address gets a GUID, every submission records the address that sent it, and the
review page lists people with a **Deny & delete** action that removes
everything they sent and blocks them from sending more. Denial is keyed by
address, so it holds however they come back — including on the GUID cookie.

```yaml
# /opt/desktop-services/compose.yaml, on the upload-api service
"SUBMIT_REQUIRES_IDENTITY": "true"
```

then `docker compose up -d --no-deps upload-api`. Order matters: until the
Access application exists, nothing populates the identity header that
`/submit/whoami` reads, so every submission is refused. Create the app first.

For the record on the LAN portal: `cookbook.home.arpa` is a Caddy route on
`10.0.0.6`, but it proxies to the *dev* stack on `10.0.0.44:8789`, not to the
production container, so it is not a second way into production.

Keep the `Origin` check and the rate limit either way — they stop another site
posting through a visitor's browser, and bulk abuse. Cloudflare Turnstile is
worth adding alongside an allow-list, but it is not a substitute: it separates
bots from humans, not friends from strangers.

#### The house door

Requests that arrive over the LAN portal count as local. nginx decides that from
the port the request came in on — 8791, published on loopback only and reached
solely by the `lan-portals` Caddy on `10.0.0.6` — and passes `X-Ingress: lan`.
The service attributes those to `LAN_SUBMITTER_EMAIL` (default `home@local`), so
nobody indoors is asked to sign in or to produce a personal link.

Being on the house network *is* the credential, which means guests on the Wi-Fi
and anything else on the LAN get in too. If that is not what you want, do not
point `cook.perezdev.com` at the portal from Pi-hole.

Setup, once:

1. Caddy, in `/opt/lan-portals/Caddyfile` on `10.0.0.6`:

   ```caddyfile
   cook.perezdev.com {
    tls internal
    reverse_proxy 127.0.0.1:8791
   }
   ```

2. Publish the LAN listener on the site host's compose file, on the
   `my-cookbook` service: `"ports": ["127.0.0.1:8791:8791"]`.

3. Pi-hole: point `cook.perezdev.com` at `10.0.0.6`. Add it as a dnsmasq
   `address=/cook.perezdev.com/10.0.0.6` line rather than only an A record, so
   AAAA lookups are answered locally too — otherwise clients prefer the real
   Cloudflare IPv6 and land back on the sign-in.

## Recipe source files

Maintain recipes as Markdown files under `docs/recipes/`. You do not need to
hand-maintain matching HTML files.

MkDocs reads the Markdown source, applies the theme/templates/plugins, and
generates static HTML into `site/` during `mkdocs build`. The `site/` directory
is build output and is ignored by Git; Docker regenerates it during image builds.

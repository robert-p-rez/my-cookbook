# my-cookbook

MkDocs cookbook site for `https://cook.perezdev.com`, with a
production container image and a Docker Compose deploy target.

## Local development

Run the live-reload dev server in Docker:

```bash
docker compose -f compose.dev.yml up --build
```

Then open `http://localhost:8789`.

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
`com.getarcaneapp.arcane.updater: 'false'` and `update-check: 'false'`, so
nothing rebuilds or updates it on its own — it keeps serving the image it was
last given until someone replaces it by hand. The tunnel is token-based with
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

Editing a file here does **not** change the public site. Deploying means
building a new image and updating the `desktop-services` stack on `10.0.0.6` —
replace the pinned digest, or point that service back at a build context, then
recreate it.

## Recommended hardening

- Keep inbound port `8789` closed at the firewall; the proxy reaches the
  container over the external Docker network.
- Port `8789` is not one of Cloudflare's default HTTP proxy ports. Use the
  proxy service URL above rather than pointing a proxied DNS record directly to
  `:8789`.

## Recipe image submissions

- Users submit batches at `https://cook.perezdev.com/submit/`.
- Review and delete submissions at
  `https://cook.perezdev.com/admin/uploads/`.
- The submit, review, and upload API routes should be protected by Cloudflare
  Access in the Cloudflare dashboard/proxy layer. The upload API trusts that
  anything reaching `/api/*` came through that protected route.
- Images and manifests live in private storage and are never served directly by
  Nginx: the named volume `my-cookbook_cookbook-uploads` here, and the bind
  mount `/opt/desktop-services/data/cookbook-uploads` on `10.0.0.6`.
- The upload API accepts validated JPEG, PNG, and WebP files, with a maximum of
  20 images per submission, 15 MB per image, and 90 MB per batch. The batch
  limit stays below Cloudflare's 100 MB request limit on Free and Pro plans.
- Delete each submission from the review page after its recipe has been added
  to the cookbook.

## Recipe source files

Maintain recipes as Markdown files under `docs/recipes/`. You do not need to
hand-maintain matching HTML files.

MkDocs reads the Markdown source, applies the theme/templates/plugins, and
generates static HTML into `site/` during `mkdocs build`. The `site/` directory
is build output and is ignored by Git; Docker regenerates it during image builds.

"""Installed cookbook pull worker. No host commands are loaded from the checkout."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urlencode
from urllib.request import Request, urlopen

REPO = 'robert-p-rez/my-cookbook'
BRANCH = 'hermes'
WORKFLOW = '.github/workflows/cookbook.yml'
SHA = re.compile(r'[0-9a-f]{40}')
IMAGE = re.compile(r'sha256:[0-9a-f]{64}')


def approval(runs, sha):
    if not runs:
        return None
    r = runs[0]  # GitHub lists newest first. Never search back for a success.
    if (r.get('path') == WORKFLOW and r.get('event') == 'push'
            and (r.get('repository') or {}).get('full_name') == REPO
            and (r.get('head_repository') or {}).get('full_name') == REPO
            and r.get('head_branch') == BRANCH and r.get('head_sha') == sha
            and r.get('status') == 'completed' and r.get('conclusion') == 'success'
            and all(type(r.get(k)) is int and r[k] > 0 for k in ('id', 'run_attempt'))):
        return r['id'], r['run_attempt']
    return None


def github(sha):
    query = urlencode(dict(event='push', head_sha=sha, branch=BRANCH, per_page=100))
    req = Request(f'https://api.github.com/repos/{REPO}/actions/runs?{query}', headers={
        'Accept': 'application/vnd.github+json', 'User-Agent': 'cookbook-cd',
        'X-GitHub-Api-Version': '2022-11-28', 'Cache-Control': 'no-cache'})
    with urlopen(req, timeout=25) as response:
        data = json.load(response)
    if data['total_count'] != len(data['workflow_runs']):
        raise RuntimeError('ambiguous or incomplete workflow run list')
    return approval([r for r in data['workflow_runs'] if r.get('path') == WORKFLOW], sha)


# Overridable only so CI can stage the same contexts the host will build.
STATE = Path(os.environ.get('COOKBOOK_CD_STATE', '/var/lib/cookbook-cd'))
STACK = Path('/opt/desktop-services')
REPO_DIR = STATE / 'repo.git'
PROJECT = 'desktop-services'
SERVICES = {'my-cookbook': 'my-cookbook', 'upload-api': 'cookbook-upload-api'}
SMOKE = '/usr/local/lib/cookbook-cd/smoke.sh'
SMOKE_LOG = 'last-smoke.log'
URL = f'https://github.com/{REPO}.git'
REF = f'refs/heads/{BRANCH}'
GIT = ['git', '-c', 'core.hooksPath=/dev/null', '-c', 'credential.helper=',
       '-c', 'protocol.allow=never', '-c', 'protocol.https.allow=always']
SITE = ('Dockerfile', '.dockerignore', 'requirements.txt', 'nginx.conf', 'mkdocs.yml',
        'docs', 'hooks', 'overrides')
# The upload API is a package now: the image copies every sibling module its
# app imports, so the exported context has to carry the whole directory. Only
# the pytest suite stays behind.
API_ROOT = 'upload_service'
API_EXCLUDE = ('tests',)
API = ('Dockerfile', 'requirements.txt', '__init__.py', 'app.py')


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def cmd(*args, cwd=None, timeout=120, env=None):
    # Never inherit credentials, Docker contexts, Compose overrides or Git helpers.
    base = dict(PATH='/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
                HOME=str(STATE), DOCKER_CONFIG=str(STATE / 'docker'),
                DOCKER_HOST='unix:///var/run/docker.sock', GIT_CONFIG_NOSYSTEM='1',
                GIT_CONFIG_GLOBAL='/dev/null', GIT_TERMINAL_PROMPT='0', LC_ALL='C')
    base.update(env or {})
    # In particular, never journal Compose configuration, inspect/env or response bodies.
    return subprocess.run(args, cwd=cwd, env=base, stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          check=True, timeout=timeout).stdout


def git(repo, *args):
    return cmd(*GIT, '-C', repo, *args)


def head():
    parts = cmd(*GIT, 'ls-remote', '--exit-code', '--refs', URL, REF).decode().split()
    require(len(parts) == 2, 'invalid Git ref response')
    value, ref = parts
    require(SHA.fullmatch(value) and ref == REF, 'invalid Git ref response')
    return value


def fetch(repo, sha, floors):
    if not repo.exists():
        cmd(*GIT, 'init', '--bare', '--template=', repo)
    git(repo, 'fetch', '--no-tags', '--no-recurse-submodules', URL, REF)
    require(git(repo, 'rev-parse', 'FETCH_HEAD').decode().strip() == sha, 'HEAD moved during fetch')
    for floor in floors:
        git(repo, 'merge-base', '--is-ancestor', floor, sha)


def export(repo, sha, tmp):
    """No checkout, archive filters, symlinks, submodules or fetched host scripts."""
    site, api = Path(tmp) / 'site', Path(tmp) / 'api'
    seen = set()
    for entry in git(repo, 'ls-tree', '-rz', sha, '--', *SITE, API_ROOT).split(b'\0'):
        if not entry:
            continue
        meta, filename = entry.split(b'\t', 1)
        mode, kind, oid = meta.decode().split()
        parts = os.fsdecode(filename).split('/')
        require(mode in ('100644', '100755') and kind == 'blob' and SHA.fullmatch(oid)
                and all(p not in ('', '.', '..', '.git') for p in parts), 'unsafe build input')
        if parts[0] == API_ROOT:
            if parts[1] in API_EXCLUDE:
                continue
            dest = api.joinpath(*parts[1:])
            seen.add(parts[1])
        else:
            require(parts[0] in SITE, 'unexpected build input')
            dest = site.joinpath(*parts)
            seen.add(parts[0])
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(git(repo, 'cat-file', 'blob', oid))
        dest.chmod(0o755 if mode == '100755' else 0o644)
    require(seen >= set(SITE) | set(API), 'missing expected build inputs')
    return site, api


def stage(repo, sha, dest):
    """Export both build contexts for one revision. CI and the host share this."""
    require(bool(SHA.fullmatch(sha or '')), 'stage needs one full commit SHA')
    dest = Path(dest)
    require(not dest.exists() or not any(dest.iterdir()), 'stage destination must be empty')
    dest.mkdir(parents=True, exist_ok=True)
    return export(Path(repo), sha, dest)


def smoke(images, sha):
    """Run the candidate pair. Its trace is the only evidence a failed run leaves."""
    log = STATE / SMOKE_LOG
    try:
        cmd('bash', SMOKE, images['my-cookbook'], images['upload-api'], sha,
            env={'SMOKE_LOG': str(log)}, timeout=900)
    except subprocess.CalledProcessError as exc:
        trace = log.read_bytes()[-2000:].decode('utf-8', 'replace') if log.exists() else ''
        raise RuntimeError(f'smoke test failed (exit {exc.returncode}); '
                           f'tail of {SMOKE_LOG}:\n{trace.rstrip()}') from None


def build(repo, sha, tmp):
    site, api = export(repo, sha, tmp)
    pins = {}
    for service, context, args in [('my-cookbook', site, ['--build-arg', f'GIT_COMMIT={sha}']),
                                   ('upload-api', api, [])]:
        iidfile = tmp / (service + '.iid')
        cmd('docker', 'build', '--iidfile', iidfile, '--label',
            f'org.opencontainers.image.revision={sha}', *args, context, timeout=1800)
        iid = iidfile.read_text().strip()
        require(IMAGE.fullmatch(iid), 'invalid image ID from builder')
        pins[service] = iid
    smoke(pins, sha)
    return pins


def unique(pairs):
    out = dict(pairs)
    require(len(out) == len(pairs), 'duplicate JSON key in Compose')
    return out


def pins(raw):
    services = json.loads(raw, object_pairs_hook=unique)['services']
    out = {}
    for name, container in SERVICES.items():
        service = services[name]
        require(service.get('container_name') == container and service.get('pull_policy') == 'never'
                and IMAGE.fullmatch(str(service.get('image'))), 'unexpected service name, policy or pin')
        out[name] = service['image']
    return out


def ws(text, i):
    match = re.compile(r'[ \r\n\t]*').match(text, i)
    return match.end() if match else i


def member(text, start, name):
    """Locate one object member without reserializing any secret-bearing JSON."""
    decoder = json.JSONDecoder()
    i = start + 1
    while True:
        i = ws(text, i)
        key, i = decoder.raw_decode(text, i)
        i = ws(text, i)
        require(text[i:i + 1] == ':', 'malformed JSON object member')
        value = ws(text, i + 1)
        _, end = decoder.raw_decode(text, value)
        if key == name:
            return value, end
        comma = text.find(',', end)
        require(comma != -1, f'JSON member {name!r} not found')
        i = comma + 1


def repin(raw, images):
    pins(raw)  # reject duplicate keys, wrong schema, ambiguous or non-local pins
    require(set(images) == set(SERVICES) and all(IMAGE.fullmatch(v) for v in images.values()),
            'invalid replacement image IDs')
    text = raw.decode('utf-8')
    services, _ = member(text, text.index('{'), 'services')
    edits = []
    for name, iid in images.items():
        service, _ = member(text, services, name)
        start, end = member(text, service, 'image')
        edits.append((start, end, json.dumps(iid)))
    for start, end, value in sorted(edits, reverse=True):
        text = text[:start] + value + text[end:]
    result = text.encode('utf-8')
    require(pins(result) == images, 'repin verification failed')
    return result


def signature(path):
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, 'Compose must be a regular unaliased inode')
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def syncdir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def staged(directory, content, source=None):
    with tempfile.NamedTemporaryFile(dir=directory, prefix='.cookbook-cd-', suffix='.json',
                                     delete=False) as f:
        path = Path(f.name)
        try:
            f.write(content)
            f.flush()
            if source:
                st = source.stat()
                os.fchown(f.fileno(), st.st_uid, st.st_gid)
                os.fchmod(f.fileno(), stat.S_IMODE(st.st_mode))
                attrs = {k: os.getxattr(source, k) for k in os.listxattr(source)}
                for k in set(os.listxattr(path)) - attrs.keys():
                    os.removexattr(path, k)
                for k, v in attrs.items():
                    if k not in os.listxattr(path) or os.getxattr(path, k) != v:
                        os.setxattr(path, k, v)
            os.fsync(f.fileno())
            yield path
        finally:
            path.unlink(missing_ok=True)


def record(name, data):
    with staged(STATE, (json.dumps(data) + '\n').encode()) as tmp:
        os.replace(tmp, STATE / name)
        syncdir(STATE)


def unpend():
    (STATE / 'pending.json').unlink()
    syncdir(STATE)


def compose(file, *args):
    cmd('docker', 'compose', '-p', PROJECT, '--project-directory', STACK, '-f', file,
        *args, cwd=STACK, timeout=180)


def up(path):
    compose(path, 'up', '-d', '--no-deps', '--no-build', '--pull', 'never', '--wait', *SERVICES)


def verify_live(images, sha):
    for service, container in SERVICES.items():
        # Do not read/dump container environments or whole inspect records.
        fmt = '{{.Image}} {{.State.Running}} {{json .Config.Labels}}'
        iid, running, payload = cmd('docker', 'inspect', '--type', 'container', '-f', fmt,
                                    container).decode().split(' ', 2)
        labels = json.loads(payload)
        expected = {'project': PROJECT, 'service': service, 'project.working_dir': str(STACK),
                    'project.config_files': str(STACK / 'compose.yaml')}
        require(all(labels.get('com.docker.compose.' + k) == v for k, v in expected.items())
                and not labels.get('com.docker.compose.project.environment_file')
                and iid == images[service] and running == 'true', 'live Compose identity or pin drift')
    def get(path):
        return cmd('docker', 'exec', SERVICES['my-cookbook'], 'wget', '-T', '10', '-qO-',
                   'http://127.0.0.1:8789/' + path)
    page = get('')
    require(page and (not sha or b'<code>' + sha[:12].encode() + b'</code>' in page),
            'live site build probe failed')
    require(json.loads(get('api/health')).get('status') == 'ok', 'live proxied API health probe failed')


def guard(path, sig):
    alias = path.with_name('compose.json')
    require(alias.is_symlink() and alias.resolve(strict=True) == path and signature(path) == sig,
            'Compose changed concurrently; refusing to overwrite')


def cutover(sha, run, images, deployed, fresh):
    path = STACK / 'compose.yaml'
    oldsig = signature(path)
    guard(path, oldsig)
    original = path.read_bytes()
    old = pins(original)
    oldsha = deployed['sha'] if deployed else None
    require(not deployed or old == deployed['images'], 'deployed pins differ from Compose')
    verify_live(old, oldsha)
    # previous.json contains only two rollback IDs & revision, never the rest of the stack.
    previous = {'images': old, 'sha': oldsha}
    candidate = {'sha': sha, 'images': images, 'run_id': run[0], 'run_attempt': run[1]}
    wanted = repin(original, images)
    with staged(STACK, wanted, path) as prepared:
        compose(prepared, 'config', '--quiet')
        fresh()  # check GitHub authorization and HEAD again after build/smoke and validation
        guard(path, oldsig)
        record('previous.json', previous)
        record('pending.json', {'previous': previous, 'candidate': candidate})
        guard(path, oldsig)
        os.replace(prepared, path)
        syncdir(STACK)
    sig = signature(path)
    require(path.read_bytes() == wanted, 'concurrent edit at cutover; see pending.json')
    try:
        guard(path, sig)
        up(path)
        verify_live(images, sha)
        guard(path, sig)
    except Exception:
        # A partially successful Compose up is also rolled back. Never undo an operator edit.
        guard(path, sig)
        with staged(STACK, original, path) as rollback:
            compose(rollback, 'config', '--quiet')
            guard(path, sig)
            os.replace(rollback, path)
            syncdir(STACK)
        restored = signature(path)
        require(path.read_bytes() == original, 'concurrent change during rollback')
        up(path)
        verify_live(old, oldsha)
        guard(path, restored)
        unpend()
        raise
    record('deployed.json', candidate)
    unpend()


def read(name):
    path = STATE / name
    return json.loads(path.read_bytes()) if path.exists() else None


@contextmanager
def lock():
    fd = os.open(STATE / 'lock', os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def run():
    require(STATE.is_dir(), 'state directory is missing')
    with lock():
        require(read('pending.json') is None, 'a previous run is unresolved; inspect state first')
        require((STATE / 'floor').is_file(), 'state/floor is missing; seed it from a reviewed revision')
        floor = (STATE / 'floor').read_text().strip()
        require(SHA.fullmatch(floor), 'state/floor must hold one reviewed full commit SHA')
        deployed = read('deployed.json')
        sha = head()
        if deployed is not None and deployed.get('sha') == sha:
            return  # already live; never spend API budget re-confirming a no-op
        run_id = github(sha)
        if run_id is None:
            return  # newest push run for the branch is missing, unrelated or not green
        # Never rewind: keep the reviewed bootstrap floor and the last deployed revision.
        floors = [floor, *([deployed['sha']] if deployed else [])]
        scratch = Path(tempfile.mkdtemp(dir=STATE))
        try:
            fetch(REPO_DIR, sha, floors)
            images = build(REPO_DIR, sha, scratch)

            def fresh():
                require(head() == sha, 'branch moved after the run was confirmed')
                require(github(sha) == run_id, 'authorizing workflow run changed before cutover')

            cutover(sha, run_id, images, deployed, fresh)
        finally:
            if not os.environ.get('COOKBOOK_CD_KEEP'):
                shutil.rmtree(scratch, ignore_errors=True)


def main(argv=None):
    args = list(sys.argv[1:]) if argv is None else list(argv)
    try:
        if args[:1] == ['--stage']:
            require(len(args) == 4, 'usage: worker.py --stage <repo> <sha> <dest>')
            site, api = stage(args[1], args[2], args[3])
            print(f'site={site}')
            print(f'api={api}')
        else:
            require(not args, f'unknown arguments: {args}')
            run()
    except Exception as exc:  # message only; Compose/env contents are never logged
        raise SystemExit(f'cookbook-cd: {exc}')


if __name__ == '__main__':
    main()

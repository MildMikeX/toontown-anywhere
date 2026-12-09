#!/usr/bin/env python3
"""Nightly update and restart of the Toontown: Anywhere server.

What one run does (at 04:00 Central on ts1, see ot-nightly.timer):
  1. Pulls the game code (fork branch `anywhere`) and the resource packs (toontown-anywhere-resources).
  2. Works out what changed: server code files, the DC files, the client code pack, the resource packs.
  3. Backs up the database, copies the changed code into the running container, restarts it, and waits for the three districts.
  4. Checks that the DC hash the RUNNING server expects is the one in the pack players will download. If not, or if the server does
     not come up, the old files are put back and the server is restarted again (nothing is published).
  5. Only then publishes the new code pack and resource packs (server first, pack second: the order that avoids error 125).
  6. Saves the container as the new image, and posts the result to Discord.
It restarts every night even when nothing changed (that also clears the server's memory growth).

Safety switches: `touch <work>/HOLD` makes the run restart only (no updates) until the file is removed.
Dry run (changes nothing, restarts nothing):  nightly_update.py --dry-run ...

Everything it needs is in <work>: fork/ and resources/ (git checkouts, never edit them by hand), build/ (the pack builder), pylib/ (pytz
taken from the running image), logs/. Run as root on ts1 (needs docker); on the Zima test copy as the normal user (see docs/OPERATIONS.md).
"""
import argparse
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile

CODE_DIRS = ["otp", "toontown", "otpy"]
DC_FILES = ["etc/otp.dc", "etc/toon.dc"]            # the order Astron reads them in
# Single files that also live in the container, outside the code folders: (path in the fork, where it goes). A destination that does not start
# with / is under /ot/src. (The image gets these from docker/Dockerfile's COPY lines; /ot/nginx.conf is only the build-time source of the
# nginx config, the running one is /etc/nginx/conf.d/default.conf.)
EXTRA_FILES = [
    ("etc/twhitelist.dat", "etc/twhitelist.dat"),
    ("etc/Configrc.prc", "etc/Configrc.prc"),
    ("docker/live.prc", "etc/live.prc"),
    ("docker/auth_service.py", "/ot/auth_service.py"),
    ("docker/wsbridge.py", "/ot/wsbridge.py"),
    ("docker/discord_status.py", "/ot/discord_status.py"),
    ("docker/mod.html", "/ot/mod.html"),
    ("docker/run.sh", "/ot/run.sh"),
    ("docker/nginx.conf", "/etc/nginx/conf.d/default.conf"),
]


def dest_path(key):
    """Where a file named `key` (a path under /ot/src, or an absolute one) lives in the container."""
    return key if key.startswith("/") else "/ot/src/" + key
MANIFEST_PY = r'''
import hashlib, json, os, sys
out = {}
for p in json.loads(sys.stdin.read()):
    full = os.path.join("/ot/src", p)
    if os.path.isdir(full):
        for r, ds, fs in os.walk(full):
            ds[:] = [d for d in ds if d != "__pycache__"]
            for f in fs:
                if not f.endswith(".pyc"):
                    fp = os.path.join(r, f)
                    out[os.path.relpath(fp, "/ot/src")] = hashlib.md5(open(fp, "rb").read()).hexdigest()
    elif os.path.isfile(full):
        out[p] = hashlib.md5(open(full, "rb").read()).hexdigest()
json.dump(out, sys.stdout)
'''
DC_HASH_PY = r'''
import sys
from panda3d.core import Filename
from panda3d.direct import DCFile
d = DCFile()
for p in sys.argv[1:]:
    assert d.read(Filename(p)), p
print("HASH", d.getHash() & 0xFFFFFFFF)
'''


class Fail(Exception):
    pass


class NotReady(Fail):
    """The GitHub build of this commit is not published yet (image mode)."""


LOG = []


def log(msg):
    line = "%s %s" % (time.strftime("%H:%M:%S"), msg)
    LOG.append(line)
    print(line, flush=True)


# The job runs as root, but its clones may have been made by another user (an admin running a dry run). Git refuses those with
# "dubious ownership" (it stopped the first real run, 2026-12-09). The clones are this script's own work folders, so trust them,
# for the git commands of this process only (nothing is written to any git config file).
os.environ["GIT_CONFIG_COUNT"] = "1"
os.environ["GIT_CONFIG_KEY_0"] = "safe.directory"
os.environ["GIT_CONFIG_VALUE_0"] = "*"


def sh(cmd, check=True, input=None, cwd=None, env=None, timeout=None, binary=False):
    r = subprocess.run(cmd, input=input, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd, env=env, timeout=timeout)
    if check and r.returncode:
        raise Fail("%s failed (%d): %s" % (" ".join(map(str, cmd[:5])), r.returncode, r.stderr.decode("utf-8", "replace")[-500:]))
    return r.stdout if binary else r.stdout.decode("utf-8", "replace")


def md5_file(path):
    return hashlib.md5(open(path, "rb").read()).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Updater:
    def __init__(self, a):
        self.a = a
        self.C = a.container
        self.work = a.work
        self.web = os.path.join(a.root, "web", "root")
        self.packs_dir = os.path.join(self.web, "_packs")
        self.fork = os.path.join(self.work, "fork")
        self.res = os.path.join(self.work, "resources")
        self.stamp = time.strftime("%Y%m%d-%H%M")
        self.notes = []                 # lines for the Discord post
        self.warnings = []
        self.changed_code = []
        self.dc_changed = False
        self.res_changed = []
        self.new_pack = None            # path of the rebuilt _code.zip when it should be published
        self.fork_head = None
        self.old_head = None
        self.rollback_tar = None
        self.created = []               # files that did not exist in the container before this run
        self.copied = False
        self.webrepo = os.path.join(a.work, "webrepo")
        self.web_head = None
        self.web_changed = False
        self.wu = None                  # web_update.WebUpdate when the page or glue differ
        self.image_changed = False      # image mode: the running server must be replaced by the image built for the fork's head
        self.image_switched = False
        self.image_ref = self.image_id = self.rollback_tag = None

    # ---- docker -------------------------------------------------------------------------------------------------------------
    def dk(self, *args, input=None, check=True, binary=False, timeout=None):
        return sh(["docker"] + list(args), input=input, check=check, binary=binary, timeout=timeout)

    def running(self):
        return self.dk("inspect", "-f", "{{.State.Running}}", self.C, check=False).strip() == "true"

    def container_manifest(self, paths):
        out = self.dk("exec", "-i", self.C, "python", "-c", MANIFEST_PY, input=json.dumps(paths).encode(), timeout=600)
        return json.loads(out)

    def container_dc_hash(self, host_dir_with_dc):
        """DC hash of otp.dc + toon.dc in a folder on this machine, worked out by the game's own Panda inside the container."""
        self.dk("exec", self.C, "rm", "-rf", "/tmp/nightly_dc")
        self.dk("cp", host_dir_with_dc, "%s:/tmp/nightly_dc" % self.C)
        out = self.dk("exec", "-i", self.C, "python", "-c", DC_HASH_PY, "/tmp/nightly_dc/otp.dc", "/tmp/nightly_dc/toon.dc")
        return int(re.search(r"HASH (\d+)", out).group(1))

    # ---- step 1: fetch ------------------------------------------------------------------------------------------------------
    def fetch(self):
        for url, path, branch in ((self.a.fork_url, self.fork, self.a.fork_branch), (self.a.resources_url, self.res, None)):
            if not os.path.isdir(os.path.join(path, ".git")):
                shutil.rmtree(path, ignore_errors=True)
                cmd = ["git", "clone", "-q", "--single-branch"] + (["-b", branch] if branch else []) + [url, path]
                sh(cmd, timeout=3600)
            else:
                sh(["git", "fetch", "-q", "origin"] + ([branch] if branch else []), cwd=path, timeout=3600)
                sh(["git", "reset", "-q", "--hard", "FETCH_HEAD" if branch else "origin/HEAD"], cwd=path)
        self.fork_head = sh(["git", "rev-parse", "HEAD"], cwd=self.fork).strip()
        self.merged = self.merged_since_last(self.fork, self.load_state().get("head"), self.fork_head)
        if self.a.web:
            self.fetch_web()

    def fetch_web(self):
        """The web repository (page, glue, pack builder). A failure here only switches the web update off for this run."""
        try:
            path = self.webrepo
            if not os.path.isdir(os.path.join(path, ".git")):
                shutil.rmtree(path, ignore_errors=True)
                sh(["git", "clone", "-q", "--single-branch", "-b", self.a.web_branch, self.a.web_url, path], timeout=3600)
            else:
                sh(["git", "fetch", "-q", "origin", self.a.web_branch], cwd=path, timeout=3600)
                sh(["git", "reset", "-q", "--hard", "FETCH_HEAD"], cwd=path)
            self.web_head = sh(["git", "rev-parse", "HEAD"], cwd=path).strip()
            self.merged += ["[web] " + m for m in self.merged_since_last(path, self.load_state().get("web_head"), self.web_head)]
            for f in ("make_ot_packs.py", "NOTICE.txt"):                  # the pack builder always comes from the repository
                src, dst = os.path.join(path, "web", f), os.path.join(self.work, "build", f)
                if os.path.exists(src) and os.path.isdir(os.path.dirname(dst)) and (not os.path.exists(dst) or md5_file(src) != md5_file(dst)):
                    shutil.copy2(src, dst)
                    log("updated the pack builder %s from the web repository" % f)
        except Exception as e:
            self.web_head = None
            log("web repository not available, no web update this time: %s" % e)

    def diff_web(self):
        self.wu = None
        if not (self.a.web and self.web_head):
            return
        try:
            import web_update
            wu = web_update.WebUpdate(self.webrepo, os.path.join(self.a.root, "web"), self.stamp, log)
            if wu.plan():
                self.wu = wu
                self.web_changed = True
            log("web page and glue: %s" % (wu.describe() or "nothing differs"))
            self.notes += wu.notes
        except Exception as e:
            log("web update could not be planned: %s" % e)

    def publish_web(self):
        if self.wu and self.web_changed:
            self.wu.publish()
            self.notes.append("Web: " + self.wu.describe())

    def merged_since_last(self, repo, old, new):
        """Subjects of the commits merged into a repository's branch since the last update that was deployed (for the Discord post)."""
        if not old or not new or old == new:
            return []
        r = subprocess.run(["git", "log", "--first-parent", "--format=%s%x1f%b%x1e", "%s..%s" % (old, new)],
                           cwd=repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if r.returncode:
            return []
        out = []
        for rec in r.stdout.decode("utf-8", "replace").split("\x1e"):
            subject, _, body = rec.strip().partition("\x1f")
            m = re.match(r"Merge pull request #(\d+)", subject)
            if m:                                           # GitHub puts the pull request's title in the body of its merge commit
                title = next((l.strip() for l in body.splitlines() if l.strip()), subject)
                subject = "%s (PR #%s)" % (title, m.group(1))
            if subject:
                out.append(subject)
        return out

    # ---- step 2: what changed -----------------------------------------------------------------------------------------------
    def fork_manifest(self):
        out = {}
        for p in CODE_DIRS:
            for r, ds, fs in os.walk(os.path.join(self.fork, p)):
                ds[:] = [d for d in ds if d not in ("__pycache__", ".git")]
                for f in fs:
                    if not f.endswith(".pyc"):
                        fp = os.path.join(r, f)
                        out[os.path.relpath(fp, self.fork).replace(os.sep, "/")] = md5_file(fp)
        for p in DC_FILES:
            out[p] = md5_file(os.path.join(self.fork, p))
        for src, key in self.extras():
            out[key] = md5_file(os.path.join(self.fork, src))
        return out

    def extras(self):
        skip = [s for s in self.a.skip.split(",") if s]
        return [(s, k) for s, k in EXTRA_FILES if k not in skip and os.path.exists(os.path.join(self.fork, s))]

    def source_of(self, key):
        """The file in the fork checkout that goes to `key`."""
        for s, k in EXTRA_FILES:
            if k == key:
                return os.path.join(self.fork, s)
        return os.path.join(self.fork, key)

    def diff_code(self):
        want = self.fork_manifest()
        have = self.container_manifest(CODE_DIRS + DC_FILES + [k for s, k in self.extras()])
        self.changed_code = sorted(f for f, m in want.items() if have.get(f) != m)
        self.created = [f for f in self.changed_code if f not in have]
        self.dc_changed = any(f in self.changed_code for f in DC_FILES)
        log("server code: %d files differ from the running container%s" % (len(self.changed_code), " (DC files changed)" if self.dc_changed else ""))

    # ---- image mode: the server is the image GitHub built for this commit, not files copied into the old container ----------------
    SERVER_PATHS = ["otp", "toontown", "otpy", "etc", "docker", "astron", "linux", "requirements.txt", ".dockerignore"]

    def load_state(self):
        try:
            return json.load(open(os.path.join(self.work, "state.json")))
        except (OSError, ValueError):
            return {}

    def save_state(self):
        st = self.load_state()
        st.update({"head": self.fork_head, "time": time.time()})
        if self.web_head:
            st["web_head"] = self.web_head
        if self.a.image and self.image_ref:
            st.update({"image_head": self.fork_head, "image_tag": self.image_ref.rsplit(":", 1)[1], "image_id": self.image_id})
        json.dump(st, open(os.path.join(self.work, "state.json"), "w"))

    def diff_image(self):
        """Pull the image built for the fork's head and decide whether the running server differs from it."""
        tag = "sha-" + self.fork_head[:7]
        ref = "%s:%s" % (self.a.image, tag)
        r = subprocess.run(["docker", "pull", "-q", ref], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=1800)
        if r.returncode:
            raise NotReady("the image for %s is not available yet (%s)" % (self.fork_head[:7], r.stderr.decode("utf-8", "replace").strip()[-200:]))
        self.image_ref = ref
        self.image_id = self.dk("image", "inspect", ref, "--format", "{{.Id}}").strip()
        old = self.load_state().get("image_head")
        changed = True
        if old:
            r = subprocess.run(["git", "diff", "--name-only", old, self.fork_head, "--"] + self.SERVER_PATHS, cwd=self.fork,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            if r.returncode == 0:
                names = r.stdout.decode().split()
                changed = bool(names)
                self.changed_code = names            # the files that differ from what was deployed last time (for the report)
        if self.a.force_image:
            changed = True
        self.image_changed = changed
        mine = self.container_manifest(DC_FILES)
        self.dc_changed = any(mine.get(f) != md5_file(os.path.join(self.fork, f)) for f in DC_FILES)
        log("server image %s: %s%s" % (tag, "differs from what is running (%d files)" % len(self.changed_code) if changed and old else
                                       "first switch to the GitHub image" if changed else "same as what is running",
                                       " (DC files changed)" if self.dc_changed and changed else ""))

    def recreate(self):
        sh(self.a.recreate_cmd.split(), timeout=600)

    def deploy_image(self):
        """Save the running container (for a rollback), point :vps at the new image, recreate the container from it."""
        img = self.a.image
        # Some runtime data is written inside the container, outside every mounted folder (parties, caroling progress). A recreated
        # container would start without it, so copy it to the folders that are mounted into the new container first (see --carry).
        for pair in [x for x in self.a.carry.split(",") if x]:
            host, cont = pair.split(":", 1)
            os.makedirs(host, exist_ok=True)
            self.dk("cp", "%s:%s/." % (self.C, cont), host, check=False)
            log("carried %s over to %s" % (cont, host))
        self.rollback_tag = "%s:%s-before-%s" % (img, self.a.local_tag, self.stamp)
        self.dk("commit", "--pause=false", "-m", "before " + self.image_ref, self.C, self.rollback_tag, timeout=900)
        self.dk("tag", self.image_ref, "%s:%s" % (img, self.a.local_tag))
        self.image_switched = True
        log("recreating %s from %s" % (self.C, self.image_ref))
        ok = self.restart_and_wait(action=self.recreate)
        return ok

    def prune_images(self):
        img = self.a.image
        tags = self.dk("images", img, "--format", "{{.Tag}}").split()
        for prefix in (self.a.local_tag + "-before-",):
            for t in sorted(x for x in tags if x.startswith(prefix))[:-5]:
                self.dk("rmi", "%s:%s" % (img, t), check=False)
        keep = {"sha-" + (self.fork_head or "")[:7], self.load_state().get("image_tag")}        # this one and the one running before it
        for t in tags:
            if t.startswith("sha-") and t not in keep:
                self.dk("rmi", "%s:%s" % (img, t), check=False)

    def diff_resources(self):
        for f in sorted(os.listdir(self.res)):
            if not f.endswith(".zip"):
                continue
            new = os.path.join(self.res, f)
            cur = os.path.join(self.packs_dir, f)
            if not os.path.exists(cur) or os.path.getsize(cur) != os.path.getsize(new) or sha256_file(cur) != sha256_file(new):
                self.res_changed.append(f)
        log("resource packs that differ: %s" % (", ".join(self.res_changed) or "none"))

    # ---- step 3: build the client code pack ---------------------------------------------------------------------------------
    def build_pack(self):
        build = os.path.join(self.work, "build")
        stage = os.path.join(self.work, "stage")
        shutil.rmtree(stage, ignore_errors=True)
        os.makedirs(stage)
        for p in CODE_DIRS + ["etc"]:
            shutil.copytree(os.path.join(self.fork, p), os.path.join(stage, p), ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"))
        for f in ("LICENSE", "LICENSE-AGPL-3.0"):
            if os.path.exists(os.path.join(self.fork, f)):
                shutil.copy2(os.path.join(self.fork, f), stage)
        os.makedirs(os.path.join(stage, "resources"))                # no resource folders: the resource packs come ready-made from their repo
        shutil.rmtree(os.path.join(build, "build"), ignore_errors=True)
        pylib = os.path.join(self.work, "pylib")                      # pytz exactly as the running server has it
        shutil.rmtree(pylib, ignore_errors=True)
        os.makedirs(pylib)
        self.dk("cp", "%s:/usr/local/lib/python3.9/site-packages/pytz" % self.C, os.path.join(pylib, "pytz"))
        env = dict(os.environ, OT_DIR=stage, PYTHONPATH=pylib)
        out = sh([sys.executable, os.path.join(build, "make_ot_packs.py")], cwd=build, env=env, timeout=1800)
        self.warnings = [l.strip() for l in out.splitlines() if "WARNING" in l]
        built = os.path.join(build, "build", "site", "_packs", "_code.zip")
        z = zipfile.ZipFile(built)
        names = {i.filename: i.CRC for i in z.infolist()}
        live_path = os.path.join(self.packs_dir, "_code.zip")
        live = {i.filename: i.CRC for i in zipfile.ZipFile(live_path).infolist()} if os.path.exists(live_path) else {}
        if z.testzip() is not None or "_code/etc/otp.dc" not in names or "_code/toontown/toonbase/ToontownStart.py" not in names:
            raise Fail("the rebuilt code pack looks broken, not using it")
        if live and len(names) < 0.95 * len(live):
            raise Fail("the rebuilt code pack has %d files but the live one has %d, not using it" % (len(names), len(live)))
        if names != live:
            self.new_pack = built
            log("code pack: rebuilt, differs from the published one (%d files, %d KB)%s" % (
                len(names), os.path.getsize(built) // 1024, "; %d patch warnings" % len(self.warnings) if self.warnings else ""))
        else:
            log("code pack: identical to the published one")

    # ---- step 4: deploy -----------------------------------------------------------------------------------------------------
    def backup(self):
        if self.a.backup_cmd:
            sh(self.a.backup_cmd.split(), timeout=900)
            log("database backup done")

    def extract_resources(self):
        """Put new and changed resource files in the folders the server reads (they are raw files there, the packs hold .bam as .bam.pz)."""
        if not self.a.resources_dir:
            return
        import zlib
        for f in self.res_changed:
            new = zipfile.ZipFile(os.path.join(self.res, f))
            cur_path = os.path.join(self.packs_dir, f)
            old = {i.filename: i.CRC for i in zipfile.ZipFile(cur_path).infolist()} if os.path.exists(cur_path) else {}
            n = 0
            for i in new.infolist():
                if i.is_dir() or old.get(i.filename) == i.CRC:
                    continue
                name, data = i.filename, new.read(i)
                if name.endswith(".bam.pz"):
                    name, data = name[:-3], zlib.decompress(data)
                dest = os.path.join(self.a.resources_dir, name)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest + ".new", "wb") as w:
                    w.write(data)
                os.replace(dest + ".new", dest)
                n += 1
            log("resources: %s, %d files updated in the server's folder" % (f, n))

    def snapshot_and_copy(self):
        have = [f for f in self.changed_code if f not in self.created]
        self.rollback_tar = os.path.join(self.work, "rollback-%s.tar" % self.stamp)
        # (tar names are relative to / in both directions, so files under /ot/src and the few outside it travel the same way)
        names = "\n".join(dest_path(f).lstrip("/") for f in have)
        data = self.dk("exec", "-i", self.C, "tar", "-cf", "-", "-C", "/", "-T", "-", input=names.encode(), binary=True) if have else b""
        open(self.rollback_tar, "wb").write(data)
        buf = io.BytesIO()
        now = int(time.time())
        with tarfile.open(fileobj=buf, mode="w") as t:
            for f in self.changed_code:
                full = self.source_of(f)
                ti = tarfile.TarInfo(dest_path(f).lstrip("/"))
                ti.size = os.path.getsize(full)
                ti.mode, ti.uid, ti.gid, ti.mtime = (0o755 if f.endswith(".sh") else 0o644), 0, 0, now
                with open(full, "rb") as fh:
                    t.addfile(ti, fh)
        self.dk("cp", "-", "%s:/" % self.C, input=buf.getvalue(), timeout=600)
        self.copied = True
        got = self.container_manifest(self.changed_code)
        bad = [f for f in self.changed_code if got.get(f) != md5_file(self.source_of(f))]
        if bad:
            raise Fail("files did not arrive intact: %s" % ", ".join(bad[:5]))
        log("copied %d code files into %s and checked them" % (len(self.changed_code), self.C))

    def rollback(self):
        if self.image_switched:
            log("ROLLING BACK to the container image saved before the switch")
            self.dk("tag", self.rollback_tag, "%s:%s" % (self.a.image, self.a.local_tag))
            self.restart_and_wait(action=self.recreate)
            return
        if not self.copied:
            return
        log("ROLLING BACK the code files")
        if self.created:
            self.dk("exec", self.C, "rm", "-f", *[dest_path(f) for f in self.created], check=False)
        if self.rollback_tar and os.path.getsize(self.rollback_tar):
            self.dk("cp", "-", "%s:/" % self.C, input=open(self.rollback_tar, "rb").read(), check=False)
        self.restart_and_wait()

    def restart_and_wait(self, timeout=900, action=None):
        # set the old logs aside first: a start-up touches them before it empties them, so an old "Done." line would look like a new one
        self.dk("exec", self.C, "sh", "-c", "cd /ot/data/logs && for f in ud ai1 ai2 ai3; do [ -f $f.log ] && mv -f $f.log $f.log.prev; done; true", check=False)
        started = int(time.time())
        if action:
            action()                       # image mode: recreate the container from the new image instead of restarting the old one
        else:
            self.dk("restart", self.C, timeout=300)
        deadline = time.time() + timeout
        script = ('for f in ai1 ai2 ai3; do p=/ot/data/logs/$f.log; if [ -f $p ] && [ $(stat -c %%Y $p) -ge %d ] && '
                  'grep -aq "ToontownAIRepository: Done" $p; then echo ok; fi; done; '
                  'p=/ot/data/logs/ud.log; if [ -f $p ] && grep -aq "UberDOG server is ready" $p && [ $(stat -c %%Y $p) -ge %d ]; then echo ok; fi') % (started - 1, started - 1)
        while time.time() < deadline:
            time.sleep(10)
            if not self.running():
                continue
            if self.dk("exec", self.C, "sh", "-c", script, check=False).count("ok") >= 4:
                log("server is up: UberDOG and all three districts, %d min after the restart" % ((time.time() - started) // 60))
                return True
        return False

    def server_hash(self):
        spec = importlib.util.spec_from_file_location("probe", os.path.join(self.work, "probe_server_dc_hash.py"))
        probe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(probe)
        last = None
        for _ in range(6):
            try:
                return probe.ws_probe("http://127.0.0.1:%d" % self.a.port)
            except Exception as e:
                last = e
                time.sleep(10)
        raise Fail("could not ask the running server for its DC hash: %s" % last)

    def pack_hash(self, pack_path):
        tmp = os.path.join(self.work, "dc_check")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        z = zipfile.ZipFile(pack_path)
        for n in ("otp.dc", "toon.dc"):
            open(os.path.join(tmp, n), "wb").write(z.read("_code/etc/" + n).replace(b"\r", b""))
        return self.container_dc_hash(tmp)

    # ---- step 5: publish ----------------------------------------------------------------------------------------------------
    def set_owner_like(self, path, like):
        try:
            st = os.stat(like)
            os.chown(path, st.st_uid, st.st_gid)
            os.chmod(path, st.st_mode & 0o777)
        except OSError:
            pass

    def prune(self, prefix, keep):
        olds = sorted(f for f in os.listdir(self.packs_dir if "zip" in prefix else self.web) if f.startswith(prefix))
        for f in olds[:-keep]:
            try:
                os.remove(os.path.join(self.packs_dir if "zip" in prefix else self.web, f))
            except OSError:
                pass

    def publish(self):
        sizes = {}
        for f in self.res_changed:
            cur = os.path.join(self.packs_dir, f)
            if os.path.exists(cur):
                shutil.copy2(cur, "%s.before-nightly-%s" % (cur, self.stamp))
            tmp = cur + ".new"
            shutil.copy2(os.path.join(self.res, f), tmp)
            if zipfile.ZipFile(tmp).testzip() is not None:
                os.remove(tmp)
                raise Fail("%s is a broken zip, not publishing it" % f)
            self.set_owner_like(tmp, cur if os.path.exists(cur) else self.packs_dir)
            os.replace(tmp, cur)
            sizes[f[:-4]] = os.path.getsize(cur)
            self.prune(f + ".before-nightly-", 2)
        if self.new_pack:
            cur = os.path.join(self.packs_dir, "_code.zip")
            old_size = os.path.getsize(cur) if os.path.exists(cur) else -1
            if os.path.exists(cur):
                shutil.copy2(cur, "%s.before-nightly-%s" % (cur, self.stamp))
            tmp = cur + ".new"
            shutil.copy2(self.new_pack, tmp)
            if os.path.getsize(tmp) == old_size:                          # the size is part of the players' cache key: it must change
                with zipfile.ZipFile(tmp, "a") as z:
                    z.comment = ("build " + self.stamp).encode()
            self.set_owner_like(tmp, cur if os.path.exists(cur) else self.packs_dir)
            os.replace(tmp, cur)
            sizes["_code"] = os.path.getsize(cur)
            self.prune("_code.zip.before-nightly-", 5)
        if not sizes:
            return
        for name in ("packs.json", "packs_hd.json"):
            path = os.path.join(self.web, name)
            if not os.path.exists(path):
                continue
            shutil.copy2(path, "%s.before-nightly-%s" % (path, self.stamp))
            packs = json.load(open(path))
            known = {p[0]: p for p in packs}
            for n, s in sizes.items():
                if n in known:
                    if name == "packs.json" or n == "_code":
                        known[n][1] = s
                elif name == "packs.json":
                    packs.append([n, s])
            tmp = path + ".new"
            open(tmp, "w").write(json.dumps(packs))
            self.set_owner_like(tmp, path)
            os.replace(tmp, path)
            self.prune(name + ".before-nightly-", 5)
        log("published: %s" % ", ".join("%s (%d KB)" % (n, s // 1024) for n, s in sizes.items()))
        self.notes.append("Published: " + ", ".join(sorted(sizes)))

    def commit_image(self):
        if not self.a.commit_image or not self.changed_code:
            return
        img, tag = self.a.commit_image, "vps-nightly-" + self.stamp
        old = self.dk("inspect", self.C, "--format", "{{.Image}}").strip()
        self.dk("tag", old, "%s:vps-before-%s" % (img, tag))
        self.dk("commit", "--pause=false", "-m", "nightly update " + (self.fork_head or "")[:7], self.C, "%s:%s" % (img, tag), timeout=900)
        self.dk("tag", "%s:%s" % (img, tag), "%s:vps" % img)
        log("saved the container as %s:vps (so a recreate keeps the update)" % img)
        tags = self.dk("images", img, "--format", "{{.Tag}}").split()
        for prefix in ("vps-nightly-", "vps-before-vps-nightly-"):
            olds = sorted(t for t in tags if t.startswith(prefix))
            for t in olds[:-5]:
                self.dk("rmi", "%s:%s" % (img, t), check=False)

    # ---- reporting ----------------------------------------------------------------------------------------------------------
    @staticmethod
    def read_url(path):
        try:
            return open(path).read().strip() if path else ""
        except OSError:
            return ""

    def post(self, text, attach=None, alert=False):
        """Post to the updates channel (--updates-webhook-file); a failure (alert=True) also goes to the error channel (--webhook-file).
        With no updates webhook set, everything goes to the --webhook-file one, as before."""
        updates, errors = self.read_url(self.a.updates_webhook_file), self.read_url(self.a.webhook_file)
        urls = [updates or errors]
        if alert and errors and errors not in urls:
            urls.append(errors)
        for url in urls:
            if url:
                self.send(url, text, attach)

    def send(self, url, text, attach=None, embeds=None):
        boundary = "----nightly%d" % int(time.time())
        crlf = "\r\n"
        payload = {"content": text[:1900], "allowed_mentions": {"parse": []}}
        if embeds:
            payload["embeds"] = embeds
        meta = json.dumps(payload)
        parts = [("--" + boundary + crlf + 'Content-Disposition: form-data; name="payload_json"' + crlf + "Content-Type: application/json" + crlf + crlf + meta + crlf).encode()]
        if attach:
            parts.append(("--" + boundary + crlf + 'Content-Disposition: form-data; name="files[0]"; filename="nightly-%s.txt"' % self.stamp + crlf +
                          "Content-Type: text/plain" + crlf + crlf).encode() + attach.encode("utf-8", "replace")[:6 * 1024 * 1024] + crlf.encode())
        parts.append(("--" + boundary + "--" + crlf).encode())
        req = urllib.request.Request(url, data=b"".join(parts), method="POST", headers={
            "Content-Type": "multipart/form-data; boundary=" + boundary, "User-Agent": "ToontownAnywhere-Nightly (1.0)"})
        try:
            urllib.request.urlopen(req, timeout=60).read()
        except Exception as e:
            print("discord post failed:", e, flush=True)

    # Commit subjects that are plumbing, not news for players: left out of the highlights post.
    NOISE = re.compile(r"^(merge\b|ci\b|ops\b|docs?\b|chore\b|test\b|build\b|refactor\b|claude review|discord feed|nightly|readme|contributing|"
                       r"add the remaster|bump|revert|update (the )?(readme|docs|workflow))", re.I)

    def highlights(self):
        """Player-facing list: the merged pull requests' titles, cleaned up, without the plumbing. Empty if there is no news."""
        out, seen = [], set()
        for m in getattr(self, "merged", None) or []:
            title = re.sub(r"\s*\(PR #\d+\)\s*$", "", m.replace("[web] ", "", 1)).strip()
            title = re.split(r"(?<=[.!?])\s", title, 1)[0].strip().rstrip(".")      # first sentence only
            if not title or self.NOISE.match(title) or title.lower() in seen:
                continue
            seen.add(title.lower())
            out.append(title[0].upper() + title[1:])
        return out

    def post_highlights(self, attach=None):
        """The success post for the updates channel: a headline and what is new. The technical details shrink to one footer line.
        Nothing new for players (only plumbing, or an unchanged night) = no post at all; failures are reported elsewhere."""
        news = self.highlights()
        if not news:
            log("no player-facing news: no highlights post")
            return
        shown = ["• " + (t if len(t) <= 140 else t[:137] + "...") for t in news[:10]]
        if len(news) > 10:
            shown.append("• ...and %d more" % (len(news) - 10))
        tech = []
        if self.fork_head:
            tech.append("build %s" % self.fork_head[:7])
        if self.res_changed:
            tech.append("new art and sounds")
        if self.dc_changed:
            tech.append("new game version, so old clients will refresh")
        embed = {"title": "✨ %s: fresh from the workshop" % ("Toontown: Anywhere" if self.a.label == "Nightly" else self.a.label),
                 "description": ("**What's new**\n" + "\n".join(shown) + "\n\nThe servers are back up with all three districts. Reload the page to get it.")[:4000],
                 "color": 0xF1C40F, "footer": {"text": " · ".join(tech)[:200] or "Toontown: Anywhere"},
                 "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())}
        url = self.read_url(self.a.updates_webhook_file) or self.read_url(self.a.webhook_file)
        if url:
            self.send(url, "", attach, embeds=[embed])

    def summary_lines(self):
        lines = []
        if self.fork_head:
            lines.append("Code: fork `%s`, %d server files changed%s" % (self.fork_head[:7], len(self.changed_code), ", DC changed" if self.dc_changed else ""))
        if self.a.image:
            lines.append("Server: " + ("recreated from the GitHub image `%s`" % self.image_ref.rsplit(":", 1)[1] if self.image_changed and self.image_ref
                                       else "image unchanged"))
        lines.append("Client code pack: " + ("new version published" if self.new_pack else "unchanged"))
        lines.append("Resource packs: " + (", ".join(self.res_changed) if self.res_changed else "unchanged"))
        if self.a.web:
            lines.append("Web page and glue: " + (self.wu.describe() if self.wu else "unchanged"))
        if getattr(self, "merged", None):
            shown, text = [], ""
            for m in self.merged:
                item = "- " + (m if len(m) <= 110 else m[:107] + "...")
                if len(text) + len(item) > 900:
                    break
                shown.append(item)
                text += item + "\n"
            lines.append("Merged since the last update (%d):" % len(self.merged))
            lines.extend(shown)
            if len(shown) < len(self.merged):
                lines.append("- and %d more" % (len(self.merged) - len(shown)))
        if self.warnings:
            lines.append("%d patch warnings in the pack build (see attached log)" % len(self.warnings))
        return lines

    # ---- the run ------------------------------------------------------------------------------------------------------------
    def run(self):
        held = os.path.exists(os.path.join(self.work, "HOLD")) and not self.a.dry_run          # a dry run shows what the update WOULD do
        update = not held
        if held:
            log("HOLD file present: restart only, no updates")
            self.notes.append("HOLD is on: restart only, no updates.")
        if update:
            try:
                self.fetch()
                if self.a.image:
                    self.diff_image()
                else:
                    self.diff_code()
                self.diff_resources()
                self.diff_web()
                self.build_pack()
            except Fail as e:
                log("could not prepare the update: %s" % e)
                if isinstance(e, NotReady) and self.a.only_if_changed:
                    return 3                      # the dev poller tries again in a minute (the GitHub build takes under a minute)
                self.notes.append("Update skipped: %s" % e)
                self.changed_code, self.res_changed, self.new_pack, self.dc_changed, self.image_changed = [], [], None, False, False
        if self.a.dry_run:
            log("dry run: stopping here")
            print("\n".join(self.summary_lines()))
            return 0
        if self.a.only_if_changed and not (self.changed_code or self.res_changed or self.new_pack or self.image_changed):
            log("nothing changed in the server or packs: no restart")
            if self.web_changed:                  # only the page or glue changed: no restart, players stay connected
                try:
                    self.publish_web()
                except Exception as e:
                    log("web publish FAILED (its files were put back): %s" % e)
                    self.post("**%s web update FAILED, nothing changed.** %s" % (self.a.label, e), "\n".join(LOG), alert=True)
                    return 1
                self.save_state()
                if self.a.plain_reports:
                    self.post("**%s web update done.** No restart.\n%s" % (self.a.label, "\n".join(self.summary_lines() + self.notes)), None)
                else:
                    self.post_highlights()
                return 0
            self.save_state()
            return 0
        self.backup()
        try:
            self.extract_resources()
            if self.image_changed:
                ok = self.deploy_image()
            else:
                if self.changed_code and not self.a.image:
                    self.snapshot_and_copy()
                ok = self.restart_and_wait()
                if not ok and not self.changed_code:
                    log("not up after the restart, trying once more")
                    ok = self.restart_and_wait()
            if not ok:
                raise Fail("the server did not come up after the restart")
            if update:
                pack = self.new_pack or os.path.join(self.packs_dir, "_code.zip")
                server, packh = self.server_hash(), self.pack_hash(pack)
                log("DC hash: server %#x, pack %#x" % (server, packh))
                if server != packh:
                    raise Fail("the DC hash of the running server (%#x) and of the code pack (%#x) differ" % (server, packh))
                if self.a.simulate_failure:
                    raise Fail("simulated failure (test of the rollback)")
                self.publish()
                try:
                    self.publish_web()            # after the pack: a page that expects new glue or code finds it already there
                except Exception as e:
                    log("web publish FAILED (its files were put back): %s" % e)
                    self.notes.append("WEB UPDATE FAILED, the old page stays: %s" % e)
                if self.a.image:
                    self.prune_images()
                else:
                    self.commit_image()
        except Exception as e:
            log("FAILED: %s" % e)
            try:
                self.rollback()
            except Exception as e2:
                log("rollback problem: %s" % e2)
            self.post("**%s update FAILED, code rolled back, nothing published.** %s\n%s" % (self.a.label, e, "\n".join(self.summary_lines())), "\n".join(LOG), alert=True)
            return 1
        if update:
            self.save_state()
        if self.a.plain_reports:
            self.post("**%s restart done.** Server is up with all three districts.\n%s\n%s" % (self.a.label, "\n".join(self.summary_lines()), "\n".join(self.notes)),
                      "\n".join(LOG) if self.warnings or self.notes else None)
        else:
            self.post_highlights()
            if self.warnings or self.notes:         # something for the operator to look at: the technical report goes to the error channel
                errors = self.read_url(self.a.webhook_file)
                if errors:
                    self.send(errors, "**%s restart done, with notes.**\n%s\n%s" % (self.a.label, "\n".join(self.summary_lines()), "\n".join(self.notes)), "\n".join(LOG))
        return 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--root", required=True, help="the game's folder on this machine, e.g. /opt/ot-live")
    p.add_argument("--container", required=True)
    p.add_argument("--port", type=int, required=True, help="the port the game answers on, on this machine")
    p.add_argument("--work", help="default: <root>/nightly")
    p.add_argument("--webhook-file", default="", help="Discord webhook for errors (the error digest channel); also gets a copy of every failure")
    p.add_argument("--updates-webhook-file", default="", help="Discord webhook for the update reports (its own channel, apart from the commit feed and "
                   "the error digest). If the file is missing or empty, the reports go to --webhook-file instead")
    p.add_argument("--backup-cmd", default="", help="command that backs up the database, e.g. 'systemctl start ot-backup.service'")
    p.add_argument("--commit-image", default="", help="image name to save the updated container as (…:vps)")
    p.add_argument("--image", default="", help="IMAGE MODE: the GitHub image name (ghcr.io/lpuffyy/open-toontown-anywhere). The server becomes the image built for "
                   "the fork's head: it is pulled (tag sha-<commit>) and the container is recreated from it, instead of files being copied into the old container")
    p.add_argument("--recreate-cmd", default="", help="image mode: command that recreates the container from the image tagged <image>:vps, "
                   "e.g. 'docker compose -f /opt/ot-live/docker-compose.yml up -d --force-recreate ot-live'")
    p.add_argument("--local-tag", default="vps", help="image mode: the local tag the running container is created from (<image>:<tag>) and the prefix of its rollback tags. A second server on the same machine (the remaster test copy) uses its own, so the two never touch each other's images")
    p.add_argument("--force-image", action="store_true", help="image mode, test only: recreate the container even if the image is the one already deployed")
    p.add_argument("--carry", default="", help="image mode: comma-separated host_dir:container_dir pairs. The container folder's contents are copied to the host "
                   "folder (which the recreated container mounts at the same place) before the container is replaced, e.g. "
                   "/opt/ot-live/src/party_data:/ot/src/party_data")
    p.add_argument("--resources-dir", default="", help="the server's own resources folder to extract changed files into ('' = skip)")
    p.add_argument("--fork-url", default="https://github.com/lPuffyy/open-toontown-anywhere")
    p.add_argument("--fork-branch", default="anywhere")
    p.add_argument("--resources-url", default="https://github.com/lPuffyy/toontown-anywhere-resources")
    p.add_argument("--web", action="store_true", help="also publish the page and glue from the web repository (web_update.py)")
    p.add_argument("--web-url", default="https://github.com/lPuffyy/toontown-anywhere")
    p.add_argument("--web-branch", default="main")
    p.add_argument("--only-if-changed", action="store_true", help="do nothing (no restart, no post) when neither the code nor the resources changed; for the dev poller")
    p.add_argument("--skip", default="", help="comma-separated EXTRA_FILES destinations not to sync, e.g. /ot/run.sh (dev bind-mounts its own)")
    p.add_argument("--label", default="Nightly", help="name used in the Discord messages, e.g. 'Dev'")
    p.add_argument("--plain-reports", action="store_true", help="post the old technical success reports instead of the player-facing highlights post")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--simulate-failure", action="store_true", help="test only: fail after the checks, to see the rollback work")
    a = p.parse_args()
    if a.image and not a.recreate_cmd:
        p.error("--image needs --recreate-cmd")
    a.work = a.work or os.path.join(a.root, "nightly")
    os.makedirs(os.path.join(a.work, "logs"), exist_ok=True)
    lock = open(os.path.join(a.work, "lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("another nightly run is in progress")
    u = Updater(a)
    try:
        code = u.run()
    except Exception as e:                      # anything unexpected: say so, never leave it silent
        log("UNEXPECTED ERROR: %s" % e)
        u.post("**Nightly update crashed:** %s" % e, "\n".join(LOG))
        code = 1
    if not a.dry_run:
        open(os.path.join(a.work, "logs", "nightly-%s.log" % u.stamp), "w").write("\n".join(LOG))
        olds = sorted(os.listdir(os.path.join(a.work, "logs")))
        for f in olds[:-30]:
            os.remove(os.path.join(a.work, "logs", f))
        for f in sorted(x for x in os.listdir(a.work) if x.startswith("rollback-"))[:-5]:
            os.remove(os.path.join(a.work, f))
    sys.exit(code)


if __name__ == "__main__":
    main()

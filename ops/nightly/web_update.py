"""The browser PAGE and GLUE: what the web repository's web/ folder puts in a server's web folder (used by nightly_update.py --web).

Not the game's packs (those come from the fork and the resources repository) but the files around them, in <web>/_play/ and <web>/root/:

  shell files   tta-ui.js, tta-ui.css, tta-audio.js, tta-vorbis.js, sw.js, icon-*.png   copied as they are
  tta-icons.js  made from web/icons/*.png the way web/patch_web.py makes it
  glue          web/game/*.py inside the glue archives game_ot.apk (a zip) and game_ot.tar.gz (files under assets/); the page loads a
                VERSIONED copy, game_ot-<number>.tar.gz, named in index.html, so a changed glue gets a new number
  index.html    in _play/: only the ?v=<number> after a changed shell file and the glue file name are edited; the rest was built by pygbag
  landing page  web/site/index.html, robots.txt, sitemap.xml -> <web>/root/

Every file that is replaced is first copied to <name>.before-nightly-<stamp> (the last few are kept), and a failure puts them all back.
pygbag itself is not run: the page it builds is only edited in place.
"""
import base64
import io
import os
import re
import shutil
import tarfile
import time
import zipfile

SHELL_FILES = ["tta-ui.css", "tta-ui.js", "tta-audio.js", "tta-vorbis.js", "sw.js", "icon-180.png", "icon-192.png", "icon-512.png"]
ICONS = ("discord", "reddit", "facebook")
SITE_FILES = ["index.html", "robots.txt", "sitemap.xml"]
VERSIONED = ["tta-ui.css", "tta-ui.js", "tta-audio.js", "tta-icons.js"]       # the files index.html names with ?v=<number>
KEEP_BACKUPS = 3
KEEP_GLUE_COPIES = 6


def norm(b):
    return b.replace(b"\r\n", b"\n")


def read(path):
    with open(path, "rb") as f:
        return f.read()


class WebUpdate:
    def __init__(self, repo, web_dir, stamp, log=print):
        self.src = os.path.join(repo, "web")              # <web repository checkout>/web
        self.play = os.path.join(web_dir, "_play")
        self.root = os.path.join(web_dir, "root")
        self.stamp = stamp
        self.log = log
        self.shell, self.site, self.glue = [], [], {}     # what differs: file names / {glue file name: new bytes}
        self.icons_js = None                              # new text of tta-icons.js when it differs
        self.undo = []                                    # (path, backup path or None) for every file this run replaced
        self.notes = []

    # ---- what differs ---------------------------------------------------------------------------------------------------------
    def make_icons_js(self):
        icons = {}
        for name in ICONS:
            icons[name] = "data:image/png;base64," + base64.b64encode(read(os.path.join(self.src, "icons", name + ".png"))).decode()
        return "window.TTA_ICONS = " + repr(icons).replace("'", '"') + ";\n"

    def plan(self):
        """Work out what differs. Returns True when there is something to publish."""
        if not os.path.isdir(self.play):
            self.notes.append("no _play folder here, web update skipped")
            return False
        for f in SHELL_FILES:
            s, d = os.path.join(self.src, f), os.path.join(self.play, f)
            if os.path.exists(s) and (not os.path.exists(d) or norm(read(s)) != norm(read(d))):
                self.shell.append(f)
        try:
            text = self.make_icons_js()
            d = os.path.join(self.play, "tta-icons.js")
            if not os.path.exists(d) or norm(read(d)) != text.encode():
                self.icons_js = text
        except OSError as e:
            self.notes.append("icons not built: %s" % e)
        for f in SITE_FILES:
            s, d = os.path.join(self.src, "site", f), os.path.join(self.root, f)
            if os.path.exists(s) and os.path.isdir(self.root) and (not os.path.exists(d) or norm(read(s)) != norm(read(d))):
                self.site.append(f)
        apk = os.path.join(self.play, "game_ot.apk")
        gdir = os.path.join(self.src, "game")
        if os.path.exists(apk) and os.path.isdir(gdir):
            z = zipfile.ZipFile(apk)
            have = {i.filename: z.read(i) for i in z.infolist() if not i.is_dir()}
            for f in sorted(os.listdir(gdir)):
                if f.endswith(".py"):
                    new = read(os.path.join(gdir, f))
                    old = have.get("assets/" + f)
                    if old is None or norm(old) != norm(new):
                        self.glue[f] = new
        return self.changed()

    def changed(self):
        return bool(self.shell or self.icons_js or self.site or self.glue)

    def describe(self):
        parts = []
        if self.shell or self.icons_js:
            parts.append("page: " + ", ".join(self.shell + (["tta-icons.js"] if self.icons_js else [])))
        if self.glue:
            parts.append("glue: " + ", ".join(sorted(self.glue)))
        if self.site:
            parts.append("landing page: " + ", ".join(self.site))
        return "; ".join(parts)

    # ---- publishing -----------------------------------------------------------------------------------------------------------
    @staticmethod
    def like(path, other):
        try:
            st = os.stat(other)
            if hasattr(os, "chown"):
                os.chown(path, st.st_uid, st.st_gid)
            os.chmod(path, st.st_mode & 0o777)
        except OSError:
            pass

    def put(self, path, data):
        """Replace (or create) a file with a backup of the old one; the new file looks like the old one (owner, mode)."""
        old = path if os.path.exists(path) else None
        if old:
            backup = "%s.before-nightly-%s" % (path, self.stamp)
            shutil.copy2(path, backup)
            self.undo.append((path, backup))
        else:
            self.undo.append((path, None))
        tmp = path + ".new"
        with open(tmp, "wb") as f:
            f.write(data)
        if old:
            self.like(tmp, path)
        else:
            os.chmod(tmp, 0o644)
        os.replace(tmp, path)

    def new_apk(self, path):
        src = zipfile.ZipFile(path)
        out = io.BytesIO()
        done = set()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for i in src.infolist():
                name = i.filename[len("assets/"):] if i.filename.startswith("assets/") else None
                if name in self.glue:
                    z.writestr(i, self.glue[name], compress_type=zipfile.ZIP_DEFLATED)
                    done.add(name)
                else:
                    z.writestr(i, src.read(i), compress_type=i.compress_type)
            for name, data in self.glue.items():
                if name not in done:
                    z.writestr(zipfile.ZipInfo("assets/" + name, time.localtime()[:6]), data, compress_type=zipfile.ZIP_DEFLATED)
        return out.getvalue()

    def new_tar(self, path):
        src = tarfile.open(path, "r:gz")
        out = io.BytesIO()
        done = set()
        with tarfile.open(fileobj=out, mode="w:gz") as t:
            for m in src.getmembers():
                name = m.name[len("assets/"):] if m.name.startswith("assets/") else None
                if name in self.glue:
                    m.size = len(self.glue[name])
                    t.addfile(m, io.BytesIO(self.glue[name]))
                    done.add(name)
                else:
                    t.addfile(m, src.extractfile(m) if m.isfile() else None)
            for name, data in self.glue.items():
                if name not in done:
                    ti = tarfile.TarInfo("assets/" + name)
                    ti.size, ti.mode, ti.mtime = len(data), 0o644, int(time.time())
                    t.addfile(ti, io.BytesIO(data))
        return out.getvalue()

    def publish(self):
        n = int(time.time())                               # the new ?v= number, and the glue copy's number
        try:
            for f in self.shell:
                self.put(os.path.join(self.play, f), read(os.path.join(self.src, f)))
            if self.icons_js:
                self.put(os.path.join(self.play, "tta-icons.js"), self.icons_js.encode())
            for f in self.site:
                self.put(os.path.join(self.root, f), read(os.path.join(self.src, "site", f)))
            index_path = os.path.join(self.play, "index.html")
            index = read(index_path).decode("utf-8") if os.path.exists(index_path) else None
            if self.glue:
                self.put(os.path.join(self.play, "game_ot.apk"), self.new_apk(os.path.join(self.play, "game_ot.apk")))
                tar_path = os.path.join(self.play, "game_ot.tar.gz")
                if os.path.exists(tar_path):
                    self.put(tar_path, self.new_tar(tar_path))
                    copy = os.path.join(self.play, "game_ot-%d.tar.gz" % n)
                    shutil.copy2(tar_path, copy)
                    self.undo.append((copy, None))
                    self.like(copy, tar_path)
                    if index is not None:
                        index, k = re.subn(r"game_ot-\d+\.tar\.gz", "game_ot-%d.tar.gz" % n, index)
                        if not k:
                            self.notes.append("index.html names no versioned glue copy: players may keep the old glue")
            if index is not None:
                changed = set(self.shell) | ({"tta-icons.js"} if self.icons_js else set())
                for f in VERSIONED:
                    if f in changed:
                        index, k = re.subn(r'((?:src|href)=")%s(?:\?v=\d+)?(")' % re.escape(f), r"\g<1>%s?v=%d\g<2>" % (f, n), index)
                        if not k:
                            self.notes.append("index.html does not load %s" % f)
                if index.encode("utf-8") != read(index_path):
                    self.put(index_path, index.encode("utf-8"))
        except Exception:
            self.rollback()
            raise
        self.prune()
        self.log("web: published %s" % self.describe())

    def rollback(self):
        for path, backup in reversed(self.undo):
            try:
                if backup:
                    shutil.copy2(backup, path)
                elif os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass
        self.undo = []

    def prune(self):
        for d in (self.play, self.root):
            if not os.path.isdir(d):
                continue
            names = os.listdir(d)
            bases = {n.split(".before-nightly-")[0] for n in names if ".before-nightly-" in n}
            for b in bases:
                olds = sorted(n for n in names if n.startswith(b + ".before-nightly-"))
                for n in olds[:-KEEP_BACKUPS]:
                    try:
                        os.remove(os.path.join(d, n))
                    except OSError:
                        pass
        copies = sorted((n for n in os.listdir(self.play) if re.fullmatch(r"game_ot-\d+\.tar\.gz", n)), key=lambda n: int(re.findall(r"\d+", n)[0]))
        for n in copies[:-KEEP_GLUE_COPIES]:                # the newest few stay: a page a phone still has cached names an older one
            try:
                os.remove(os.path.join(self.play, n))
            except OSError:
                pass

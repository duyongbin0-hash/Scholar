"""
Checks for the cloud version. Uses a throwaway data folder and never calls a real model.
    python tests/test_cloud.py
"""
import asyncio
import os
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

TMP = Path(tempfile.mkdtemp(prefix="scholar-cloud-test-"))
os.environ.update(
    SCHOLAR_DATA_DIR=str(TMP / "data"),
    SCHOLAR_SKILLS_DIR=str(TMP / "skills"),
    SCHOLAR_AUTH_FILE=str(TMP / "auth.json"),
    SCHOLAR_BASE_PATH="/scholar/",
    SCHOLAR_MAX_UPLOAD_MB="1",
)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import unittest

import httpx

from app import auth, main, server_disk, storage
from app import database as db

PASSWORD = "test-only-" + os.urandom(6).hex()


def run(coro):
    return asyncio.run(coro)


async def call(method, url, cookie=None, ip="1.1.1.1", **kw):
    headers = {"x-real-ip": ip, **kw.pop("headers", {})}
    if cookie:
        headers["cookie"] = f"{auth.COOKIE_NAME}={cookie}"
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        return await c.request(method, url, headers=headers, **kw)


class CloudTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()

    def setUp(self):
        auth._fails.clear()
        auth.write_password(PASSWORD)
        self.cookie = auth.make_session()

    def req(self, method, url, **kw):
        return run(call(method, url, cookie=self.cookie, **kw))

    def new_conv(self, title="t"):
        return self.req("POST", "/api/conversations", json={"title": title}).json()

    # ----- login -----
    def test_everything_needs_login(self):
        for method, url in [("GET", "/api/conversations"), ("GET", "/api/storage"), ("GET", "/api/settings"),
                            ("GET", "/static/app.js"), ("GET", "/static/../app/auth.py"), ("POST", "/api/conversations"),
                            ("GET", "/docs"), ("GET", "/openapi.json"), ("POST", "/"), ("POST", "/api/logout")]:
            self.assertEqual(run(call(method, url)).status_code, 401, url)
        page = run(call("GET", "/"))
        self.assertIn("login-form", page.text)
        self.assertNotIn("app-shell", page.text)

    def test_login_flow(self):
        bad = run(call("POST", "/api/login", json={"password": "nope"}))
        self.assertEqual(bad.status_code, 401)
        ok = run(call("POST", "/api/login", json={"password": PASSWORD}))
        self.assertEqual(ok.status_code, 200)
        sc = ok.headers["set-cookie"].lower()
        for part in ("httponly", "secure", "samesite=lax", "path=/scholar/"):
            self.assertIn(part, sc)
        token = ok.headers["set-cookie"].split("=", 1)[1].split(";")[0].strip('"')
        self.assertEqual(run(call("GET", "/api/conversations", cookie=token)).status_code, 200)

    def test_rate_limit_is_per_ip(self):
        codes = [run(call("POST", "/api/login", ip="9.9.9.9", json={"password": "x"})).status_code for _ in range(9)]
        self.assertEqual(codes, [401] * 8 + [429])
        self.assertEqual(run(call("POST", "/api/login", ip="8.8.8.8", json={"password": PASSWORD})).status_code, 200)

    def test_forged_and_old_sessions_fail(self):
        for bad in (self.cookie[:-1] + ("0" if self.cookie[-1] != "0" else "1"), "x.y", ".", "é.1", ""):
            self.assertFalse(auth.is_valid_session(bad), bad)
        time.sleep(0.02)
        auth.write_password(PASSWORD + "-changed")
        self.assertFalse(auth.is_valid_session(self.cookie))

    def test_no_password_file_refuses_all(self):
        auth.AUTH_FILE.unlink()
        self.assertEqual(self.req("GET", "/api/conversations").status_code, 401)
        self.assertEqual(run(call("POST", "/api/login", json={"password": PASSWORD})).status_code, 503)

    # ----- files and storage -----
    def test_upload_storage_delete(self):
        conv = self.new_conv("存储测试")
        before = self.req("GET", "/api/storage").json()
        body = b"a" * 300_000
        up = self.req("POST", f"/api/conversations/{conv['id']}/upload", files=[("files", ("论文.txt", body))])
        self.assertEqual(up.status_code, 200)
        att = up.json()["uploaded"][0]
        with db.get_conn() as c:
            stored = c.execute("SELECT stored_path FROM attachments WHERE id=?", (att["id"],)).fetchone()[0]
        self.assertTrue(stored.startswith("uploads/"), stored)
        self.assertEqual(self.req("GET", f"/api/attachments/{att['id']}/raw").content, body)

        r = self.req("GET", "/api/storage").json()
        size = lambda rep: next(p["bytes"] for p in rep["scholar"]["parts"] if p["key"] == "uploads")
        self.assertEqual(size(r) - size(before), 300_000)
        mine = next(f for f in r["files"] if f["id"] == att["id"])
        self.assertEqual((mine["filename"], mine["size_bytes"], mine["conversation_title"]), ("论文.txt", 300_000, "存储测试"))
        self.assertEqual(r["scholar"]["total"], sum(p["bytes"] for p in r["scholar"]["parts"]))

        self.assertEqual(self.req("DELETE", f"/api/attachments/{att['id']}").status_code, 200)
        self.assertEqual(size(self.req("GET", "/api/storage").json()), size(before))

    def test_upload_limits_leave_nothing_behind(self):
        conv = self.new_conv()
        folder = db.UPLOADS_DIR / conv["id"]
        big = self.req("POST", f"/api/conversations/{conv['id']}/upload", files=[("files", ("big.bin", b"x" * 1_200_000))])
        self.assertEqual(big.status_code, 413)
        self.assertEqual(list(folder.iterdir()), [])
        real = storage.free_bytes
        storage.free_bytes = lambda: storage.MIN_FREE_BYTES
        try:
            full = self.req("POST", f"/api/conversations/{conv['id']}/upload", files=[("files", ("a.txt", b"hello"))])
        finally:
            storage.free_bytes = real
        self.assertEqual(full.status_code, 507)
        self.assertEqual(list(folder.iterdir()), [])

    def test_disk_levels(self):
        self.assertEqual([storage.level(x * storage.GB) for x in (1, 3, 20)], ["full", "warn", "ok"])

    def test_paths_from_desktop_version(self):
        win = r"C:\Users\me\academic-dual-lab\data\uploads\conv1\ab_论文.pdf"
        self.assertEqual(Path(db.resolve_stored_path(win)), db.UPLOADS_DIR / "conv1" / "ab_论文.pdf")
        self.assertEqual(Path(db.resolve_stored_path("uploads/c/f.txt")), db.UPLOADS_DIR / "c" / "f.txt")
        for evil in ("../../etc/passwd", "uploads/../../x", "/etc/passwd"):
            self.assertTrue(Path(db.resolve_stored_path(evil)).is_relative_to(db.UPLOADS_DIR), evil)

    def test_settings_cannot_change_cli_path(self):
        self.req("PUT", "/api/settings", json={"claude_cli_path": "/bin/sh", "proxy_url": "http://x", "theme": "light"})
        s = self.req("GET", "/api/settings").json()
        self.assertEqual((s["claude_cli_path"], s["proxy_url"], s["theme"]), ("", "", "light"))

    def test_model_files_list_download_delete(self):
        conv = self.new_conv("生成")
        ws = db.WORKSPACES_DIR / conv["id"]
        (ws / "子目录").mkdir(parents=True)
        (ws / "__pycache__").mkdir()
        (ws / "__pycache__" / "x.pyc").write_bytes(b"x")
        (ws / "子目录" / "结果 1.html").write_bytes(b"<script>1</script>")
        (ws / "fig.png").write_bytes(b"png")
        gen = db.GENERATED_DIR / conv["id"]
        gen.mkdir(parents=True)
        (gen / "0a1b2c3d_fig.png").write_bytes(b"png")
        (gen / "0a1b2c3e_only.png").write_bytes(b"only")

        base = f"/api/conversations/{conv['id']}/files"
        files = {f["filename"]: f for f in self.req("GET", base).json()["files"]}
        self.assertEqual(set(files), {"子目录/结果 1.html", "fig.png", "only.png"})
        url = f"/api/files/{conv['id']}/workspace/子目录/结果 1.html"
        self.assertEqual(run(call("GET", url)).status_code, 401)
        r = self.req("GET", url)
        self.assertEqual((r.content, r.headers["content-type"]), (b"<script>1</script>", "application/octet-stream"))
        self.assertTrue(r.headers["content-disposition"].startswith("attachment"))
        r = self.req("GET", f"/api/files/{conv['id']}/generated/0a1b2c3e_only.png")
        self.assertIn('filename="only.png"', r.headers["content-disposition"])
        self.assertIn("子目录/结果 1.html", [f["filename"] for f in self.req("GET", "/api/storage").json()["outputs"]])
        self.assertEqual(self.req("DELETE", url).status_code, 200)
        self.assertEqual(self.req("GET", url).status_code, 404)

    def test_model_files_cannot_escape(self):
        from app import outputs

        conv = self.new_conv()["id"]
        other = self.new_conv()["id"]
        for c in (conv, other):
            (db.WORKSPACES_DIR / c).mkdir(parents=True, exist_ok=True)
            (db.WORKSPACES_DIR / c / "a.txt").write_text("x")
        self.assertTrue(outputs.resolve(conv, "workspace", "a.txt").is_file())
        for c, area, rel in [(conv, "workspace", f"../{other}/a.txt"), (conv, "workspace", str(db.DB_PATH)), (conv, "uploads", "a.txt"),
                             ("..", "workspace", "scholar_dual.db"), (".", "workspace", f"{conv}/a.txt"), ("", "workspace", f"{conv}/a.txt"),
                             (f"{conv}/../{other}", "workspace", "a.txt"), (conv, "workspace", "")]:
            with self.assertRaises(FileNotFoundError, msg=(c, area, rel)):
                outputs.resolve(c, area, rel)
        r = self.req("DELETE", f"/api/files/{conv}/workspace/..%2F{other}%2Fa.txt")
        self.assertEqual(r.status_code, 404)
        self.assertTrue((db.WORKSPACES_DIR / other / "a.txt").exists())

    def test_server_storage(self):
        asked = []

        def fake(request):
            asked.append(request)
            if request["op"] == "scan":
                return {"ok": True, "n": len(asked)}
            return {"ok": True, "deleted": ["/tmp/x"], "failed": [], "freed": 5}

        old, server_disk._ask, server_disk._last = server_disk._ask, fake, None
        try:
            self.assertEqual(run(call("GET", "/api/server-storage")).status_code, 401)
            self.assertEqual([self.req("GET", u).json()["n"] for u in ("/api/server-storage", "/api/server-storage", "/api/server-storage?refresh=true")], [1, 1, 2])
            bad = self.req("POST", "/api/server-storage/delete", json={"ids": ["a"], "password": "nope"})
            self.assertEqual((bad.status_code, len(asked)), (403, 2))
            good = self.req("POST", "/api/server-storage/delete", json={"ids": ["a"], "password": PASSWORD})
            self.assertEqual((good.status_code, asked[-1]["ids"]), (200, ["a"]))
            self.assertEqual(self.req("GET", "/api/server-storage").json()["n"], 4)
            codes = [self.req("POST", "/api/server-storage/delete", ip="7.7.7.7", json={"ids": [], "password": "x"}).status_code for _ in range(9)]
            self.assertEqual(codes, [403] * 8 + [429])
        finally:
            server_disk._ask, server_disk._last = old, None

    def test_server_storage_helper_down(self):
        def down(request):
            raise ConnectionRefusedError

        old, server_disk._ask, server_disk._last = server_disk._ask, down, None
        try:
            self.assertEqual(self.req("GET", "/api/server-storage").status_code, 503)
        finally:
            server_disk._ask = old

    # ----- admin -----
    def test_design(self):
        self.assertEqual(run(call("GET", "/api/appearance")).status_code, 401)
        self.assertEqual(run(call("PUT", "/api/appearance", json={"name": "x"})).status_code, 401)
        sent = {"name": " <b>研究</b> ", "accent": "#AA3366", "codex_color": "red;}", "font": "comic", "font_size": 99, "width": "wide",
                "show_quota": False, "custom_css": "x" * 30000, "unknown": 1}
        d = self.req("PUT", "/api/appearance", json=sent).json()["design"]
        self.assertEqual((d["name"], d["accent"], d["codex_color"], d["font"], d["font_size"], d["width"], d["show_quota"], len(d["custom_css"])),
                         ("<b>研究</b>", "#aa3366", "", "system", 14.5, "wide", False, 20000))
        self.assertNotIn("unknown", d)
        got = self.req("GET", "/api/appearance").json()
        self.assertEqual((got["design"], len(got["build"])), (d, 12))
        page = run(call("GET", "/")).text
        self.assertIn("&lt;b&gt;研究&lt;/b&gt;", page)
        self.assertIn("#aa3366", page)
        self.assertNotIn("{{", page)
        self.req("PUT", "/api/appearance", json={})
        self.assertEqual(self.req("GET", "/api/appearance").json()["design"], got["defaults"])

    def test_page_carries_build(self):
        page = self.req("GET", "/").text
        self.assertNotIn("{{", page)
        build = self.req("GET", "/api/appearance").json()["build"]
        self.assertEqual(page.count(build), 3)

    # ----- opening on a blank conversation -----
    def test_fresh_conversation(self):
        self.assertEqual(run(call("POST", "/api/conversations/fresh", json={})).status_code, 401)
        fresh = lambda **kw: self.req("POST", "/api/conversations/fresh", json=kw).json()
        used = self.new_conv("used")["id"]
        self.req("PATCH", f"/api/conversations/{used}", json={"preferred_mode": "both", "claude_effort": "high", "codex_model": "m-1"})
        db.add_message(conversation_id=used, role="user", content="q")
        a = fresh()
        self.assertEqual((a["preferred_mode"], a["claude_effort"], a["title"]), ("both", "high", "新学术研究对话"))
        # a model picked without sending anything is kept too, and "default" never replaces a real model
        self.req("PATCH", f"/api/conversations/{a['id']}", json={"codex_model": "m-2", "codex_effort": "low"})
        self.req("PATCH", f"/api/conversations/{used}", json={"codex_model": "default"})
        again = fresh()
        self.assertEqual((again["id"], again["codex_model"], again["codex_effort"], again["preferred_mode"]), (a["id"], "m-2", "low", "both"))
        # unused ones are not listed, also not inside a project or with a skill ticked; one with a file or a name is
        listed = lambda: {c["id"] for c in self.req("GET", "/api/conversations").json()["conversations"]}
        project = self.req("POST", "/api/projects", json={"name": "p"}).json()["project"]["id"]
        in_project = fresh(project_id=project)["id"]
        self.req("PATCH", f"/api/conversations/{in_project}", json={"active_skills": ["x"]})
        self.assertIn(used, listed())
        self.assertFalse(listed() & {a["id"], in_project})
        self.assertNotEqual(fresh(folder="other")["id"], a["id"])
        self.req("POST", f"/api/conversations/{a['id']}/upload", files={"files": ("a.txt", b"x")})
        self.assertIn(a["id"], listed())
        b = fresh()
        self.assertNotEqual(b["id"], a["id"])
        db.update_conversation(b["id"], {"title": "named by the user"})
        self.assertIn(b["id"], listed())
        c = fresh()
        self.assertNotEqual(c["id"], b["id"])
        db.add_message(conversation_id=c["id"], role="user", content="q")
        self.assertNotEqual(fresh()["id"], c["id"])

    def test_old_files_are_cleaned(self):
        from app import retention

        def conv_with_files(title, used_days_ago, file_days_ago):
            conv = self.new_conv(title)["id"]
            att = self.req("POST", f"/api/conversations/{conv}/upload", files=[("files", ("a.txt", b"12345"))]).json()["uploaded"][0]["id"]
            out = db.WORKSPACES_DIR / conv / "fig.png"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"png")
            stamp = lambda days: datetime.fromtimestamp(time.time() - days * 86400, timezone.utc).isoformat(timespec="seconds")
            os.utime(out, (time.time(), time.time() - file_days_ago * 86400))
            db.add_message(conversation_id=conv, role="user", content="keep me")
            with db.get_conn() as c:
                c.execute("UPDATE attachments SET created_at=? WHERE id=?", (stamp(file_days_ago), att))
                c.execute("UPDATE conversations SET updated_at=? WHERE id=?", (stamp(used_days_ago), conv))
            return conv, att, out

        left = lambda f: (db.get_attachment(f[1]) is not None, f[2].exists())
        old = conv_with_files("old", 61, 61)
        young = conv_with_files("young", 59, 59)
        active = conv_with_files("old file, still used", 1, 200)
        self.assertEqual(run(call("GET", "/api/retention")).status_code, 401)
        r = self.req("GET", "/api/retention").json()
        self.assertEqual((r["days"], r["count"], r["bytes"]), (60, 2, 8))
        self.assertEqual(self.req("GET", "/api/retention?days=30").json()["count"], 4)
        self.assertEqual(self.req("GET", "/api/retention").json()["days"], 60)  # asking changes nothing
        for bad in (-1, 99999):
            self.assertEqual(self.req("PUT", "/api/retention", json={"days": bad}).status_code, 400)
            self.assertEqual(self.req("POST", "/api/retention/clean", json={"days": bad}).status_code, 400)

        self.req("PUT", "/api/retention", json={"days": 0})
        self.assertEqual(retention.clean(retention.days_setting()), {"count": 0, "bytes": 0})
        self.assertEqual(left(old), (True, True))
        self.req("PUT", "/api/retention", json={"days": 60})
        self.assertEqual(self.req("POST", "/api/retention/clean", json={"days": 60}).json(), {"count": 2, "bytes": 8})
        self.assertEqual([left(f) for f in (old, young, active)], [(False, False), (True, True), (True, True)])
        self.assertEqual(db.list_messages(old[0])[0]["content"], "keep me")
        self.assertEqual(self.req("GET", "/api/retention").json()["last"]["count"], 2)

    def test_trash(self):
        import json
        from unittest import mock

        from app import trash

        home = TMP / "home"
        listed = lambda: {c["id"] for c in self.req("GET", "/api/conversations").json()["conversations"]}
        in_trash = lambda: {c["id"]: c for c in self.req("GET", "/api/trash").json()["conversations"]}
        ago = lambda days: datetime.fromtimestamp(time.time() - days * 86400, timezone.utc).isoformat(timespec="seconds")

        def filled(title):
            conv = self.new_conv(title)["id"]
            att = self.req("POST", f"/api/conversations/{conv}/upload", files=[("files", ("a.txt", b"12345"))]).json()["uploaded"][0]["id"]
            db.add_message(conversation_id=conv, role="user", content=f"secret of {title}")
            for root in (db.WORKSPACES_DIR, db.GENERATED_DIR):
                (root / conv).mkdir(parents=True, exist_ok=True)
                (root / conv / "f.png").write_bytes(b"png")
            workspace = str(db.WORKSPACES_DIR / conv)
            session = str(uuid.uuid4())
            project = home / ".claude/projects" / "".join(ch if ch.isascii() and ch.isalnum() else "-" for ch in workspace)
            rollout = home / ".codex/sessions/2027" / f"rollout-x-{session}.jsonl"
            image = home / ".codex/generated_images" / session / "i.png"
            history = home / ".claude/file-history" / session / "h"
            for f, text in ((project / f"{session}.jsonl", "{}"), (image, "i"), (history, "h"),
                            (rollout, json.dumps({"payload": {"id": session, "cwd": workspace}}) + "\n")):
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text)
            folders = [root / conv for root in (db.UPLOADS_DIR, db.WORKSPACES_DIR, db.GENERATED_DIR)]
            return SimpleNamespace(id=conv, att=att, session=session, left=lambda: [p.exists() for p in (*folders, project, image, history, rollout)])

        def codex(cmd, **_):
            self.assertEqual(cmd[:3], ["codex", "delete", "--force"])
            next(home.rglob(f"rollout-x-{cmd[3]}.jsonl")).unlink()
            return SimpleNamespace(returncode=0, stderr=b"")

        gone, whole = [False] * 7, [True] * 7
        with mock.patch.object(trash, "CLI_HOME", home), mock.patch.object(trash, "find_cli_binary", lambda _: "codex"), \
                mock.patch.object(trash.subprocess, "run", codex):
            a, b, c, keep = (filled(t) for t in "abck")
            self.assertEqual(run(call("DELETE", f"/api/conversations/{a.id}")).status_code, 401)
            for x in (a, b, c):
                self.assertEqual(self.req("DELETE", f"/api/conversations/{x.id}").status_code, 200)
            self.assertEqual(self.req("DELETE", f"/api/conversations/{a.id}").status_code, 404)
            self.assertFalse(listed() & {a.id, b.id, c.id})
            self.assertEqual(self.req("GET", f"/api/conversations/{a.id}").status_code, 404)
            self.assertEqual(self.req("PATCH", f"/api/conversations/{a.id}", json={"title": "x"}).status_code, 404)
            self.assertEqual((in_trash()[a.id]["messages"], in_trash()[a.id]["bytes"]), (1, 11))
            self.assertEqual(a.left(), whole)

            # restored exactly as it was
            self.assertEqual(self.req("POST", f"/api/trash/{b.id}/restore").status_code, 200)
            self.assertEqual(self.req("POST", f"/api/trash/{b.id}/restore").status_code, 404)
            self.assertIn(b.id, listed())
            self.assertEqual(self.req("GET", f"/api/conversations/{b.id}").json()["messages"][0]["content"], "secret of b")

            # three days later a is removed everywhere, c (not yet three days) and the others stay
            blank_old, blank_new = (self.new_conv("新学术研究对话")["id"] for _ in range(2))
            with db.get_conn() as conn:
                conn.execute("UPDATE conversations SET deleted_at=? WHERE id=?", (ago(3.01), a.id))
                conn.execute("UPDATE conversations SET deleted_at=? WHERE id=?", (ago(2.9), c.id))
                conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (ago(1.1), blank_old))
            trash.purge_expired()
            self.assertEqual((a.left(), db.get_attachment(a.att)), (gone, None))
            self.assertEqual([x.left() for x in (b, c, keep)], [whole] * 3)
            self.assertEqual(set(in_trash()) & {a.id, c.id}, {c.id})
            self.assertIsNone(db.get_conversation(blank_old))
            self.assertIsNotNone(db.get_conversation(blank_new))

            # a live conversation cannot be deleted for good through the trash
            self.assertEqual(self.req("DELETE", f"/api/trash?conv_id={keep.id}").json()["count"], 0)
            # a failed removal keeps the entry, so that it is tried again
            with mock.patch.object(trash.subprocess, "run", lambda *_, **__: SimpleNamespace(returncode=1, stderr=b"no")):
                self.assertEqual(self.req("DELETE", f"/api/trash?conv_id={c.id}").status_code, 500)
            self.assertIn(c.id, in_trash())
            self.assertEqual(self.req("DELETE", "/api/trash").status_code, 200)
            self.assertEqual((in_trash(), c.left(), keep.left()), ({}, gone, whole))

    def test_page_starts_in_saved_theme(self):
        for theme in ("dark", "light"):
            self.req("PUT", "/api/settings", json={"theme": theme})
            for page in (self.req("GET", "/").text, run(call("GET", "/")).text):
                self.assertIn(f'data-theme="{theme}"', page)
                self.assertNotIn("{{", page)

    def test_change_password(self):
        def helper(request):
            self.assertEqual((request["op"], request["password"]), ("set_password", PASSWORD))
            auth.write_password(request["new"])
            return {"ok": True}

        body = {"current": PASSWORD, "new": "another-password"}
        old, server_disk._ask = server_disk._ask, helper
        try:
            self.assertEqual(run(call("POST", "/api/password", json=body)).status_code, 401)
            self.assertEqual(self.req("POST", "/api/password", json={**body, "current": "x"}).status_code, 403)
            self.assertEqual(self.req("POST", "/api/password", json={**body, "new": "short"}).status_code, 400)
            time.sleep(0.02)
            r = self.req("POST", "/api/password", json=body)
        finally:
            server_disk._ask = old
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.req("GET", "/api/settings").status_code, 401)
        token = r.headers["set-cookie"].split("=", 1)[1].split(";")[0].strip('"')
        self.assertEqual(run(call("GET", "/api/settings", cookie=token)).status_code, 200)
        self.assertEqual(run(call("POST", "/api/login", json={"password": PASSWORD})).status_code, 401)
        self.assertEqual(run(call("POST", "/api/login", json={"password": "another-password"})).status_code, 200)

    def test_download_page_is_public_and_limited(self):
        page = run(call("GET", "/download/"))
        self.assertEqual(page.status_code, 200)
        self.assertNotIn("{{", page.text)
        self.assertEqual(run(call("GET", "/download")).headers["location"], "download/")
        for name in ("icon.png",):
            self.assertEqual(run(call("GET", f"/download/{name}")).status_code, 200)
        for bad in ("app.js", "..%2Fapp%2Fauth.py", "%2e%2e/static/app.js", "x/../../api/settings"):
            self.assertIn(run(call("GET", f"/download/{bad}")).status_code, (401, 404), bad)
        self.assertEqual(run(call("GET", "/downloadx")).status_code, 404)

    # ----- chat -----
    def test_chat_stream_heartbeat_and_save(self):
        async def fake(prompt, *a, **k):
            await asyncio.sleep(0.25)
            yield {"type": "delta", "provider": "claude", "text": "答"}
            yield {"type": "done", "provider": "claude", "content": "答案", "model_name": "fake"}

        conv = self.new_conv()
        old = main.run_claude_stream, main.HEARTBEAT_SECONDS
        main.run_claude_stream, main.HEARTBEAT_SECONDS = fake, 0.1
        try:
            r = self.req("POST", f"/api/conversations/{conv['id']}/chat", json={"message": "问题", "mode": "claude"})
        finally:
            main.run_claude_stream, main.HEARTBEAT_SECONDS = old
        self.assertEqual(r.status_code, 200)
        self.assertIn(": ping\n\n", r.text)
        self.assertIn('"type": "complete"', r.text)
        msgs = self.req("GET", f"/api/conversations/{conv['id']}").json()["messages"]
        self.assertEqual([(m["role"], m["content"]) for m in msgs], [("user", "问题"), ("assistant", "答案")])

    def test_codex_not_logged_in_is_not_logged_in(self):
        from app import cli_runners

        class Proc:
            returncode = 0

            def __init__(self, text):
                self.text = text

            async def communicate(self):
                return self.text.encode(), b""

        async def probe(text):
            async def spawn(*a, **k):
                return Proc(text)

            old = cli_runners.asyncio.create_subprocess_exec, cli_runners.find_cli_binary
            cli_runners.asyncio.create_subprocess_exec, cli_runners.find_cli_binary = spawn, lambda *a: "x"
            try:
                return (await cli_runners.check_cli_status({}))["codex"]["logged_in"]
            finally:
                cli_runners.asyncio.create_subprocess_exec, cli_runners.find_cli_binary = old

        self.assertFalse(run(probe("Not logged in")))
        self.assertTrue(run(probe("Logged in using ChatGPT")))

    def test_job_limit(self):
        conv = self.new_conv()
        old = main.list_active_jobs
        main.list_active_jobs = lambda: [{}] * main.MAX_ACTIVE_JOBS
        try:
            r = self.req("POST", f"/api/conversations/{conv['id']}/chat", json={"message": "q"})
        finally:
            main.list_active_jobs = old
        self.assertEqual(r.status_code, 429)
        self.assertEqual(self.req("GET", f"/api/conversations/{conv['id']}").json()["messages"], [])


if __name__ == "__main__":
    unittest.main(verbosity=1)

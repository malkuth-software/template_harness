"""Tests for gf_cache_server. Run: python3 -B -m unittest -v test_gf_cache_server"""

import base64
import hashlib
import http.client
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import gf_cache_server as gcs

SVC = "/twirp/github.actions.results.api.v1.CacheService/"


def b64url(obj) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")


def token(repo="1001", scopes=(("refs/heads/main", 3),)):
    claims = {"ac": json.dumps([{"Scope": s, "Permission": p} for s, p in scopes]),
              "scp": "Actions.Results:run:job", "exp": int(time.time()) + 3600}
    if repo is not None:
        claims["repository_id"] = repo
    return "%s.%s.%s" % (b64url({"typ": "JWT", "alg": "RS256"}), b64url(claims), "c2ln")


MAIN = token()
BRANCH = token(scopes=(("refs/heads/feature", 3), ("refs/heads/main", 1)))
OTHER_REPO = token(repo="2002")


class ServerCase(unittest.TestCase):
    cap = 1 << 30
    upstream = "http://127.0.0.1:9"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gfcache-")
        cfg = gcs.Config(root=self.tmp, cap=self.cap, secret=b"0123456789abcdef-test",
                         upstream=self.upstream, default_branch="refs/heads/main")
        self.srv = gcs.make_server("127.0.0.1:0", cfg)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- client helpers, shaped like @actions/cache v2 + @azure/storage-blob --
    def request(self, method, url, body=b"", headers=None):
        u = urllib.parse.urlsplit(url) if url.startswith("http") else None
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        path = (u.path + ("?" + u.query if u.query else "")) if u else url
        conn.request(method, path, body=body, headers=headers or {})
        r = conn.getresponse()
        data = r.read()
        hdrs = {k.lower(): v for k, v in r.getheaders()}
        conn.close()
        return r.status, hdrs, data

    def twirp(self, method, req, tok=MAIN):
        st, _, body = self.request("POST", SVC + method, json.dumps(req).encode(), {
            "Content-Type": "application/json", "Authorization": "Bearer " + tok})
        return st, json.loads(body)

    def put_blob(self, url, data):
        return self.request("PUT", url, data, {"x-ms-blob-type": "BlockBlob",
                                               "x-ms-version": "2026-02-06",
                                               "Content-Type": "application/octet-stream"})

    def save(self, key, data, tok=MAIN, version="v1"):
        st, r = self.twirp("CreateCacheEntry", {"key": key, "version": version}, tok)
        self.assertEqual(st, 200)
        self.assertTrue(r["ok"], r)
        st, h, _ = self.put_blob(r["signed_upload_url"], data)
        self.assertEqual(st, 201)
        st, f = self.twirp("FinalizeCacheEntryUpload",
                           {"key": key, "version": version, "size_bytes": str(len(data))}, tok)
        self.assertEqual(st, 200)
        self.assertTrue(f["ok"], f)
        return f

    def restore(self, key, restore_keys=(), tok=MAIN, version="v1"):
        req = {"key": key, "version": version}
        if restore_keys:
            req["restore_keys"] = list(restore_keys)
        st, r = self.twirp("GetCacheEntryDownloadURL", req, tok)
        self.assertEqual(st, 200)
        return r


class TestV4Flow(ServerCase):
    def test_put_blob_flow_and_range_download(self):
        data = os.urandom(100_000)
        st, r = self.twirp("CreateCacheEntry", {"key": "Linux-deps-abc", "version": "v1"})
        self.assertEqual(st, 200)
        self.assertTrue(r["ok"])
        url = r["signed_upload_url"]
        self.assertIn("sig=", url)
        st, h, _ = self.put_blob(url, data)
        self.assertEqual(st, 201)
        for k in ("etag", "last-modified", "x-ms-request-id", "x-ms-version", "content-md5"):
            self.assertIn(k, h)
        self.assertEqual(h["content-md5"],
                         base64.b64encode(hashlib.md5(data).digest()).decode())

        # Not finalized yet: never served.
        self.assertFalse(self.restore("Linux-deps-abc")["ok"])

        st, f = self.twirp("FinalizeCacheEntryUpload",
                           {"key": "Linux-deps-abc", "version": "v1", "size_bytes": "100000"})
        self.assertTrue(f["ok"])
        self.assertTrue(int(f["entry_id"]) > 0)

        r = self.restore("Linux-deps-abc", ["Linux-deps-"])
        self.assertTrue(r["ok"])
        self.assertEqual(r["matched_key"], "Linux-deps-abc")
        r2 = self.restore("Linux-deps-zzz", ["Linux-nope-", "Linux-deps-"])
        self.assertTrue(r2["ok"])
        self.assertEqual(r2["matched_key"], "Linux-deps-abc")
        self.assertFalse(self.restore("Linux-deps-abc", version="v2")["ok"])

        st, h, body = self.request("GET", r["signed_download_url"])
        self.assertEqual(st, 200)
        self.assertEqual(body, data)
        self.assertEqual(int(h["content-length"]), len(data))
        st, h, body = self.request("GET", r["signed_download_url"], headers={"Range": "bytes=10-19"})
        self.assertEqual(st, 206)
        self.assertEqual(body, data[10:20])
        self.assertEqual(h["content-range"], "bytes 10-19/100000")
        st, h, body = self.request("GET", r["signed_download_url"], headers={"Range": "bytes=-5"})
        self.assertEqual((st, body), (206, data[-5:]))
        st, _, _ = self.request("GET", r["signed_download_url"], headers={"Range": "bytes=200000-"})
        self.assertEqual(st, 416)
        st, h, body = self.request("HEAD", r["signed_download_url"])
        self.assertEqual((st, body, h["content-length"]), (200, b"", "100000"))

    def test_newest_prefix_match_wins(self):
        self.save("deps-1", b"one")
        time.sleep(0.01)
        self.save("deps-2", b"two")
        r = self.restore("deps-9", ["deps-"])
        self.assertEqual(r["matched_key"], "deps-2")

    def test_create_existing_is_not_ok(self):
        self.save("k", b"x")
        st, r = self.twirp("CreateCacheEntry", {"key": "k", "version": "v1"})
        self.assertEqual(st, 200)
        self.assertFalse(r["ok"])
        self.assertNotIn("message", r)
        # Another version of the same key is a separate entry.
        st, r = self.twirp("CreateCacheEntry", {"key": "k", "version": "v2"})
        self.assertTrue(r["ok"])
        # A second reservation while the first is uploading is refused too.
        st, r = self.twirp("CreateCacheEntry", {"key": "k", "version": "v2"})
        self.assertFalse(r["ok"])

    def test_finalize_size_mismatch(self):
        st, r = self.twirp("CreateCacheEntry", {"key": "m", "version": "v1"})
        self.put_blob(r["signed_upload_url"], b"12345")
        st, f = self.twirp("FinalizeCacheEntryUpload",
                           {"key": "m", "version": "v1", "size_bytes": "6"})
        self.assertFalse(f["ok"])
        self.assertFalse(self.restore("m")["ok"])

    def test_unknown_method_is_twirp_error(self):
        st, r = self.twirp("DeleteCacheEntry", {"key": "k"})
        self.assertEqual(st, 404)
        self.assertEqual(r["code"], "bad_route")
        self.assertIn("msg", r)

    def test_unparsable_token_uses_unknown_namespace(self):
        self.save("u", b"data", tok="garbage")
        self.assertTrue(self.restore("u", tok="not.a.jwt")["ok"])
        self.assertFalse(self.restore("u", tok=MAIN)["ok"])


class TestBlocks(ServerCase):
    def test_put_block_and_block_list(self):
        st, r = self.twirp("CreateCacheEntry", {"key": "big", "version": "v1"})
        url = r["signed_upload_url"]
        blocks = [os.urandom(300_000), os.urandom(300_000), os.urandom(123_457)]
        ids = [base64.b64encode(("prefix-%06d" % i).encode()).decode() for i in range(3)]
        # Upload out of order, as concurrent workers do.
        for i in (2, 0, 1):
            q = "&comp=block&blockid=" + urllib.parse.quote(ids[i], safe="")
            st, h, _ = self.request("PUT", url + q, blocks[i], {"x-ms-version": "2026-02-06"})
            self.assertEqual(st, 201)
            self.assertIn("content-md5", h)
            self.assertIn("x-ms-request-id", h)
        bad = ('<?xml version="1.0" encoding="UTF-8"?><BlockList><Uncommitted>%s</Uncommitted>'
               '</BlockList>' % base64.b64encode(b"prefix-999999").decode())
        st, h, body = self.request("PUT", url + "&comp=blocklist", bad.encode())
        self.assertEqual(st, 400)
        self.assertEqual(h["x-ms-error-code"], "InvalidBlockList")
        xml = ('<?xml version="1.0" encoding="UTF-8"?><BlockList>'
               + "".join("<Latest>%s</Latest>" % i for i in ids) + "</BlockList>")
        st, h, _ = self.request("PUT", url + "&comp=blocklist", xml.encode(),
                                {"Content-Type": "application/xml"})
        self.assertEqual(st, 201)
        self.assertIn("etag", h)
        self.assertIn("last-modified", h)
        total = sum(map(len, blocks))
        st, f = self.twirp("FinalizeCacheEntryUpload",
                           {"key": "big", "version": "v1", "size_bytes": str(total)})
        self.assertTrue(f["ok"], f)
        r = self.restore("big")
        st, _, body = self.request("GET", r["signed_download_url"])
        self.assertEqual(body, b"".join(blocks))

    def test_committed_blocks_can_be_reused(self):
        st, r = self.twirp("CreateCacheEntry", {"key": "re", "version": "v1"})
        url = r["signed_upload_url"]
        a, b = base64.b64encode(b"aaaa").decode(), base64.b64encode(b"bbbb").decode()
        self.request("PUT", url + "&comp=block&blockid=" + urllib.parse.quote(a), b"AAA")
        self.request("PUT", url + "&comp=blocklist",
                     ("<BlockList><Latest>%s</Latest></BlockList>" % a).encode())
        self.request("PUT", url + "&comp=block&blockid=" + urllib.parse.quote(b), b"BB")
        st, _, _ = self.request("PUT", url + "&comp=blocklist", (
            "<BlockList><Committed>%s</Committed><Uncommitted>%s</Uncommitted>"
            "<Committed>%s</Committed></BlockList>" % (a, b, a)).encode())
        self.assertEqual(st, 201)
        self.twirp("FinalizeCacheEntryUpload", {"key": "re", "version": "v1"})
        _, _, body = self.request("GET", self.restore("re")["signed_download_url"])
        self.assertEqual(body, b"AAABBAAA")


class TestScope(ServerCase):
    def test_scope_rules(self):
        self.save("main-key", b"from-main", tok=MAIN)
        # Another repository cannot see it.
        self.assertFalse(self.restore("main-key", tok=OTHER_REPO)["ok"])
        self.assertFalse(self.restore("x", ["main-"], tok=OTHER_REPO)["ok"])
        # A branch sees main's entry.
        r = self.restore("main-key", tok=BRANCH)
        self.assertTrue(r["ok"])
        # A branch writes to its own ref; main does not see it.
        self.save("branch-key", b"from-branch", tok=BRANCH)
        self.assertTrue(self.restore("branch-key", tok=BRANCH)["ok"])
        self.assertFalse(self.restore("branch-key", tok=MAIN)["ok"])
        self.assertFalse(self.restore("x", ["branch-"], tok=MAIN)["ok"])
        # A branch may create a key main already has; its own copy wins after.
        self.save("main-key", b"branch-copy", tok=BRANCH)
        _, _, body = self.request("GET", self.restore("main-key", tok=BRANCH)["signed_download_url"])
        self.assertEqual(body, b"branch-copy")
        _, _, body = self.request("GET", self.restore("main-key", tok=MAIN)["signed_download_url"])
        self.assertEqual(body, b"from-main")

    def test_read_only_token_cannot_write(self):
        ro = token(scopes=(("refs/pull/7/merge", 1), ("refs/heads/main", 1)))
        st, r = self.twirp("CreateCacheEntry", {"key": "k", "version": "v1"}, ro)
        self.assertFalse(r["ok"])
        self.assertTrue(r["message"].startswith("cache write denied:"))

    def test_identity_parsing(self):
        ident = gcs.identity_from_headers({"Authorization": "Bearer " + BRANCH}, "refs/heads/main")
        self.assertEqual(ident.repo, "1001")
        self.assertEqual(ident.write_scope, "refs/heads/feature")
        self.assertEqual(ident.read_scopes, ["refs/heads/feature", "refs/heads/main"])
        dev = gcs.identity_from_headers({"Authorization": "Bearer " + token(
            scopes=(("refs/heads/x", 3),))}, "refs/heads/develop")
        self.assertEqual(dev.read_scopes, ["refs/heads/x", "refs/heads/develop"])


class TestSignatures(ServerCase):
    def test_bad_signature_and_expiry(self):
        self.save("s", b"secret-bytes")
        url = self.restore("s")["signed_download_url"]
        st, h, _ = self.request("GET", url.replace("sig=", "sig=0"))
        self.assertEqual(st, 403)
        self.assertEqual(h["x-ms-error-code"], "AuthenticationFailed")
        eid = int(urllib.parse.urlsplit(url).path.rsplit("/", 1)[1])
        exp = int(time.time()) - 10
        expired = "/blob/c/%d?perm=r&exp=%d&sig=%s" % (eid, exp, self.srv.sign(eid, "r", exp))
        st, _, _ = self.request("GET", expired)
        self.assertEqual(st, 403)
        # A read URL does not permit writes.
        st, _, _ = self.request("PUT", url.replace("perm=r", "perm=w"), b"x",
                                {"x-ms-blob-type": "BlockBlob"})
        self.assertEqual(st, 403)
        st, _, _ = self.put_blob(url, b"x")
        self.assertEqual(st, 403)

    def test_finalized_blob_is_immutable(self):
        st, r = self.twirp("CreateCacheEntry", {"key": "imm", "version": "v1"})
        up = r["signed_upload_url"]
        self.put_blob(up, b"abc")
        self.twirp("FinalizeCacheEntryUpload", {"key": "imm", "version": "v1", "size_bytes": "3"})
        st, _, _ = self.put_blob(up, b"overwrite")
        self.assertEqual(st, 409)


class TestEviction(ServerCase):
    cap = 3000

    def test_lru_eviction_under_cap(self):
        self.save("a", b"a" * 1200)
        time.sleep(0.01)
        self.save("b", b"b" * 1200)
        time.sleep(0.01)
        self.assertTrue(self.restore("a")["ok"])  # a is now more recent than b
        time.sleep(0.01)
        self.save("c", b"c" * 1200)
        self.assertTrue(self.restore("a")["ok"])
        self.assertFalse(self.restore("b")["ok"])
        self.assertTrue(self.restore("c")["ok"])
        self.assertLessEqual(self.srv.store.ready_bytes(), self.cap)

    def test_stale_upload_dropped(self):
        st, r = self.twirp("CreateCacheEntry", {"key": "stale", "version": "v1"})
        self.put_blob(r["signed_upload_url"], b"zz")
        self.srv.store.stale_upload = -1
        self.srv.store.janitor()
        self.assertEqual(os.listdir(os.path.join(self.tmp, "uploads")), [])
        st, f = self.twirp("FinalizeCacheEntryUpload", {"key": "stale", "version": "v1"})
        self.assertFalse(f["ok"])


class FakeUpstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        FakeUpstream.seen.append((self.command, self.path, dict(self.headers.items()), body))
        out = json.dumps({"echo": body.decode(), "path": self.path}).encode()
        self.send_response(418)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Upstream", "yes")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_GET(self):
        FakeUpstream.seen.append((self.command, self.path, dict(self.headers.items()), b""))
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.end_headers()  # no Content-Length: body ends at close
        self.wfile.write(b"streamed-" * 1000)
        self.close_connection = True


class TestPassThrough(ServerCase):
    def setUp(self):
        FakeUpstream.seen = []
        self.up = ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstream)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self.upstream = "http://127.0.0.1:%d" % self.up.server_address[1]
        super().setUp()

    def tearDown(self):
        super().tearDown()
        self.up.shutdown()
        self.up.server_close()

    def test_artifact_calls_pass_through(self):
        path = "/twirp/github.actions.results.api.v1.ArtifactService/CreateArtifact?x=1"
        body = json.dumps({"name": "logs", "version": 4}).encode()
        st, h, data = self.request("POST", path, body, {
            "Content-Type": "application/json", "Authorization": "Bearer " + MAIN,
            "Connection": "keep-alive", "X-Custom": "kept"})
        self.assertEqual(st, 418)
        self.assertEqual(h["x-upstream"], "yes")
        self.assertEqual(json.loads(data), {"echo": body.decode(), "path": path})
        method, seen_path, hdrs, seen_body = FakeUpstream.seen[0]
        self.assertEqual((method, seen_path, seen_body), ("POST", path, body))
        self.assertEqual(hdrs["Authorization"], "Bearer " + MAIN)
        self.assertEqual(hdrs["X-Custom"], "kept")
        self.assertEqual(hdrs["Host"], "127.0.0.1:%d" % self.up.server_address[1])

    def test_unsized_upstream_body_is_streamed(self):
        st, h, data = self.request("GET", "/some/other/path")
        self.assertEqual(st, 200)
        self.assertEqual(data, b"streamed-" * 1000)


if __name__ == "__main__":
    unittest.main()

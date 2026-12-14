"""Tests for the test-pack store (gf_packs, served by gf_cache_server at /packs
and by its read-only LAN listener).

Run on the runner box: python3 -B -m unittest -v test_gf_packs
"""

import hashlib
import http.client
import json
import os
import shutil
import tempfile
import threading
import unittest

import gf_cache_server as gcs
import gf_jobs
import gf_packs

SECRET = b"0123456789abcdef-test"


class PacksCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gfpacks-")
        cfg = gcs.Config(root=os.path.join(self.tmp, "actions"), cap=1 << 30, secret=SECRET,
                         upstream="http://127.0.0.1:9", default_branch="refs/heads/main",
                         packs_root=os.path.join(self.tmp, "packs"), packs_cap=1 << 20, packs_hours=24)
        self.srv = gcs.make_server("127.0.0.1:0", cfg)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.reader = gf_packs.ReadOnlyServer(("127.0.0.1", 0), self.srv.packs)
        self.reader_port = self.reader.server_address[1]
        threading.Thread(target=self.reader.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.reader.shutdown()
        self.reader.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, method, path, body=b"", headers=None, port=None):
        conn = http.client.HTTPConnection("127.0.0.1", port or self.port, timeout=10)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, data, resp

    def put(self, name, body, job="nuc-1-a", token=None, extra=None):
        headers = {"X-GF-Job": job, "X-GF-Job-Token": token if token is not None else gf_jobs.job_token(SECRET, job)}
        headers.update(extra or {})
        return self.call("PUT", "/packs/" + name, body, headers)


class TestWritersClass(PacksCase):
    """No write the server cannot tie to a job (or the admin) is ever stored."""

    def test_every_unsigned_or_missigned_write_is_refused(self):
        cases = {
            "no headers": {},
            "token of another job": {"X-GF-Job": "nuc-1-a", "X-GF-Job-Token": gf_jobs.job_token(SECRET, "nuc-2-b")},
            "token without job": {"X-GF-Job-Token": gf_jobs.job_token(SECRET, "")},
            "wrong admin": {"X-GF-Admin": "0" * 64},
            "token under another secret": {"X-GF-Job": "nuc-1-a",
                                           "X-GF-Job-Token": gf_jobs.job_token(b"another-secret-0000", "nuc-1-a")},
        }
        for label, headers in cases.items():
            with self.subTest(label):
                st, _, _ = self.call("PUT", "/packs/p-%d.tar.gz" % len(label), b"x", headers)
                self.assertEqual(st, 403)
        self.assertEqual(json.loads(self.call("GET", "/packs")[1]), [])

    def test_job_and_admin_writes_are_stored(self):
        self.assertEqual(self.put("a.tar.gz", b"aaa")[0], 201)
        st, _, _ = self.call("PUT", "/packs/b.tar.gz", b"bb", {"X-GF-Admin": gf_jobs.admin_token(SECRET)})
        self.assertEqual(st, 201)

    def test_the_lan_listener_refuses_every_writing_method(self):
        headers = {"X-GF-Admin": gf_jobs.admin_token(SECRET)}
        for method in ("PUT", "POST", "DELETE", "PATCH"):
            with self.subTest(method):
                st, _, _ = self.call(method, "/packs/c.tar.gz", b"c", headers, port=self.reader_port)
                self.assertEqual(st, 405)
        self.assertEqual(self.call("GET", "/jobs", port=self.reader_port)[0], 404)
        self.assertEqual(json.loads(self.call("GET", "/packs", port=self.reader_port)[1]), [])


class TestNamesClass(PacksCase):
    """A name never reaches outside the store or its digest files."""

    def test_every_escaping_or_reserved_name_is_refused(self):
        for name in ("..", ".hidden", "a%2F..%2Fb", "a.sha256", "tmp/x", "-x", "a" * 202):
            with self.subTest(name):
                st, _, _ = self.put(name, b"x")
                self.assertIn(st, (400, 404))
        self.assertEqual(sorted(os.listdir(os.path.join(self.tmp, "packs"))), ["tmp"])


class TestContentClass(PacksCase):
    """What is read is what was written, once."""

    def test_round_trip_names_the_digest(self):
        body = os.urandom(70000)
        self.assertEqual(self.put("r.tar.gz", body)[0], 201)
        for port in (self.port, self.reader_port):
            st, data, resp = self.call("GET", "/packs/r.tar.gz", port=port)
            self.assertEqual((st, data, resp.getheader("X-GF-SHA256")), (200, body, hashlib.sha256(body).hexdigest()))

    def test_packs_are_immutable_and_digests_checked(self):
        self.assertEqual(self.put("i.tar.gz", b"one")[0], 201)
        self.assertEqual(self.put("i.tar.gz", b"two")[0], 409)
        self.assertEqual(self.put("d.tar.gz", b"x", extra={"X-GF-SHA256": "0" * 64})[0], 400)
        self.assertEqual(self.call("GET", "/packs/d.tar.gz")[0], 404)
        self.assertEqual(self.call("GET", "/packs/i.tar.gz")[1], b"one")

    def test_cap_drops_the_least_recently_read(self):
        packs = self.srv.packs
        packs.cap = 250
        for name in ("old", "mid"):
            self.assertEqual(self.put(name, b"x" * 100)[0], 201)
        os.utime(os.path.join(packs.root, "old.sha256"), (1, 1))
        packs.max_age = 1e12
        self.assertEqual(self.put("new", b"x" * 100)[0], 201)
        self.assertEqual(sorted(e["name"] for e in packs.entries()), ["mid", "new"])


if __name__ == "__main__":
    unittest.main()

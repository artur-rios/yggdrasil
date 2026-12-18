"""Tests for scripts/compose_record.py, the Compose files a deployment was made with.   python3 -m unittest discover -s scripts"""

import base64
import gzip
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "compose_record.py"


class ComposeRecordTests(unittest.TestCase):
    def setUp(self):
        self.temp = pathlib.Path(tempfile.mkdtemp(prefix="compose-record-test-"))
        self.addCleanup(shutil.rmtree, self.temp, ignore_errors=True)

    def run_script(self, *arguments, stdin=""):
        return subprocess.run([sys.executable, str(SCRIPT), *arguments], input=stdin, capture_output=True, text=True)

    def write(self, name, text):
        path = self.temp / name
        path.write_text(text)
        return str(path)

    def unpack(self, record):
        out = self.temp / f"out-{len(list(self.temp.glob('out-*')))}"
        out.mkdir()
        return out, self.run_script("unpack", str(out), stdin=record)

    def test_given_compose_files_when_packed_and_unpacked_then_they_come_back_as_written_in_order(self):
        first = self.write("docker-compose.yml", "services:\n  api:\n    environment:\n      KEY: ${HEIMDALL_KEY:?}\n")
        second = self.write("heimdall-api.proxy.yml", "services:\n  api:\n    networks: [edge]\n  # é\n")
        packed = self.run_script("pack", "app", first, second)
        self.assertEqual(packed.returncode, 0, packed.stderr)
        out, unpacked = self.unpack(packed.stdout)
        self.assertEqual(unpacked.returncode, 0, unpacked.stderr)
        lines = unpacked.stdout.splitlines()
        self.assertEqual(lines[0], "app")
        self.assertEqual(lines[1:], [str(out / "1-docker-compose.yml"), str(out / "2-heimdall-api.proxy.yml")])
        self.assertEqual([pathlib.Path(p).read_text() for p in lines[1:]],
                         [pathlib.Path(first).read_text(), pathlib.Path(second).read_text()])
        self.assertEqual(os.stat(lines[1]).st_mode & 0o777, 0o600)

    def test_given_the_same_files_when_packed_twice_then_the_record_is_the_same(self):
        path = self.write("a.yml", "services: {}\n")
        self.assertEqual(self.run_script("pack", "stacks", path).stdout, self.run_script("pack", "stacks", path).stdout)

    def test_given_an_unknown_base_when_packed_then_it_is_refused(self):
        result = self.run_script("pack", "elsewhere", self.write("a.yml", "services: {}\n"))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")

    def test_given_files_over_the_label_limit_when_packed_then_it_exits_3_with_nothing_on_stdout(self):
        noise = "".join(f"# {os.urandom(48).hex()}\n" for _ in range(2000))
        result = self.run_script("pack", "stacks", self.write("big.yml", noise))
        self.assertEqual(result.returncode, 3)
        self.assertEqual(result.stdout, "")
        self.assertIn("65536", result.stderr)

    def test_given_garbage_when_unpacked_then_it_fails_and_writes_nothing(self):
        for record in ("", "not base64 !", base64.b64encode(b"not gzip").decode(),
                       base64.b64encode(gzip.compress(b"[1, 2]")).decode(),
                       base64.b64encode(gzip.compress(json.dumps({"v": 2, "base": "app", "files": []}).encode())).decode()):
            out, result = self.unpack(record)
            self.assertEqual(result.returncode, 1, record)
            self.assertEqual(result.stdout, "")
            self.assertEqual(list(out.iterdir()), [])

    def test_given_a_record_naming_a_path_outside_when_unpacked_then_it_stays_in_the_directory(self):
        document = {"v": 1, "base": "app", "files": [{"name": "../../etc/evil.yml", "text": "x"},
                                                     {"name": "/abs/path.yml", "text": "y"}]}
        record = base64.b64encode(gzip.compress(json.dumps(document).encode())).decode()
        out, result = self.unpack(record)
        self.assertEqual(result.returncode, 0, result.stderr)
        paths = [pathlib.Path(p) for p in result.stdout.splitlines()[1:]]
        self.assertEqual(len(paths), 2)
        for path in paths:
            self.assertEqual(path.parent, out)
        self.assertEqual(sorted(p.name for p in out.iterdir()), sorted(p.name for p in paths))
        self.assertFalse((self.temp / "etc").exists())


if __name__ == "__main__":
    unittest.main()

"""Problems a first-time user can hit before any AI is involved."""
import codecs
import http.client
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from harness.app import InstanceLock, create_demo, main, make_handler
from harness.core import Manager, Problem, Store, git


class FirstRunTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def start(self, *argv):
        with patch("sys.argv", ["harness-studio", *argv]), self.assertRaises(SystemExit) as stopped:
            main()
        return str(stopped.exception)

    def test_sample_works_when_commits_are_signed_by_default(self):
        config = self.root / "gitconfig"
        config.write_text("[commit]\n\tgpgsign = true\n[gpg]\n\tformat = openpgp\n\tprogram = missing-gpg\n", encoding="utf-8")
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(config)}):
            sample = create_demo(Manager(Store(self.root / "data")))
        self.assertTrue(git(sample["project"]["path"], "rev-parse", "HEAD"))

    def test_sample_without_first_commit_is_built_again(self):
        manager = Manager(Store(self.root / "data"))
        repo = manager.store.root / "sample-repository"
        repo.mkdir()
        git(repo, "init")
        self.assertEqual(create_demo(manager)["task"]["status"], "todo")

    def test_missing_git_is_named_every_time(self):
        manager = Manager(Store(self.root / "data"))
        with patch("harness.core.subprocess.run", side_effect=FileNotFoundError()):
            for _ in range(2):
                with self.assertRaisesRegex(Problem, "Git을 설치"):
                    create_demo(manager)

    def test_new_data_folder_is_not_a_change_in_the_surrounding_repository(self):
        git(self.root, "init")
        create_demo(Manager(Store(self.root / ".harness")))
        self.assertEqual(git(self.root, "status", "--porcelain"), "")

    def test_data_folder_of_an_older_version_is_ignored_too(self):
        git(self.root, "init")
        data = self.root / ".harness"
        create_demo(Manager(Store(data)))
        InstanceLock(data).close()
        (data / ".gitignore").unlink(missing_ok=True)  # older versions did not write it
        self.assertIn(".harness/", git(self.root, "status", "--porcelain"))
        Store(data)
        self.assertEqual(git(self.root, "status", "--porcelain"), "")

    def test_folder_with_user_files_is_left_alone(self):
        for name, content in (("notes.txt", "mine"), (".gitignore", "*.log\n")):
            folder = self.root / name.strip(".")
            folder.mkdir()
            (folder / name).write_text(content, encoding="utf-8")
            for _ in range(2):  # also after the program's own files are there
                Store(folder)
            self.assertEqual((folder / name).read_text(encoding="utf-8"), content)
            self.assertEqual((folder / ".gitignore").exists(), name == ".gitignore")

    def test_second_start_and_busy_port_end_with_a_message(self):
        lock = InstanceLock(self.root / "data")
        self.addCleanup(lock.close)
        self.assertIn("이미 실행 중", self.start("--data", str(self.root / "data")))
        with patch("harness.app.ThreadingHTTPServer", side_effect=OSError("Address already in use")):
            self.assertIn("--port", self.start("--data", str(self.root / "other")))

    def test_localhost_page_is_sent_to_the_checked_address(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Manager(Store(self.root / "data"))))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            answers = {}
            for host, path in (("localhost", "/"), ("localhost", "/api/state"), ("example.com", "/")):
                client = http.client.HTTPConnection("127.0.0.1", server.server_port)
                client.request("GET", path, headers={"Host": f"{host}:{server.server_port}"})
                answers[host, path] = client.getresponse()
                client.close()
            self.assertEqual(answers["localhost", "/"].status, 302)
            self.assertEqual(answers["localhost", "/"].headers["Location"], f"http://127.0.0.1:{server.server_port}/")
            self.assertEqual(answers["localhost", "/api/state"].status, 403)
            self.assertEqual(answers["example.com", "/"].status, 403)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_demo_explains_each_step_and_stays_a_simulation(self):
        manager = Manager(Store(self.root / "data"), codex="unused")
        task = create_demo(manager)["task"]
        with patch("harness.core.time.sleep"):
            run = manager.start(task["id"], "demo")
            manager.thread.join(10)
        run = manager.detail(run["id"])
        self.assertEqual([e["kind"] for e in run["events"]], ["preflight", "worker", "tests", "reviewer", "demo_done"])
        self.assertTrue(all(e["message"].startswith("데모: 실제 실행에서는") for e in run["events"][:4]))
        self.assertTrue(run["result"]["simulation"])
        self.assertIsNone(run["workspace"])

    def test_windows_launcher_keeps_its_byte_order_mark(self):
        # Windows PowerShell 5.1 reads Korean text in the PC's old encoding without it.
        launcher = Path(__file__).parent.parent / "start.ps1"
        self.assertTrue(launcher.read_bytes().startswith(codecs.BOM_UTF8))


if __name__ == "__main__":
    unittest.main()

"""deploy.sh：建置失敗不可顯示「已更新」，並用假 ssh / docker 驗證重試與版本確認。"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / "deploy.sh"


def local_version() -> str:
    text = (ROOT / "gas_meter" / "__init__.py").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip("\"'")
    raise AssertionError("讀不到 __version__")


FAKE_SSH = r'''#!/usr/bin/env python3
import os
import pathlib
import subprocess
import sys

if len(sys.argv) < 3:
    sys.stderr.write("fake ssh: missing command\n")
    sys.exit(2)

cmd = sys.argv[2]
log = pathlib.Path(os.environ["FAKE_SSH_LOG"])
with log.open("a", encoding="utf-8") as fh:
    fh.write(cmd + "\n---\n")

nas_dir = os.environ["FAKE_NAS_DIR"]
docker_bin = os.environ["FAKE_DOCKER_BIN"]
cmd = cmd.replace("/share/Container/gas-meter", nas_dir)
cmd = cmd.replace("/share/CACHEDEV12_DATA/.qpkg/container-station/bin", docker_bin)
pathlib.Path(nas_dir).mkdir(parents=True, exist_ok=True)
proc = subprocess.run(["sh", "-c", cmd], stdin=sys.stdin.buffer)
sys.exit(proc.returncode)
'''

FAKE_DOCKER = r'''#!/bin/sh
log="${FAKE_DOCKER_LOG}"
printf 'ARGS:%s\n' "$*" >> "$log"
printf 'BUILD_TIME:%s\n' "${BUILD_TIME-}" >> "$log"
printf 'PATH:%s\n' "$PATH" >> "$log"

if [ "$1" = "compose" ]; then
  count_file="${FAKE_COMPOSE_COUNT}"
  n=0
  if [ -f "$count_file" ]; then
    n=$(cat "$count_file")
  fi
  n=$((n + 1))
  echo "$n" > "$count_file"
  fails=${FAKE_COMPOSE_FAILS:-0}
  i=1
  while [ "$i" -le 40 ]; do
    echo "compose-line-$i"
    i=$((i + 1))
  done
  if [ "$n" -le "$fails" ]; then
    echo "failed to solve: auth.docker.io: TLS handshake timeout"
    exit 1
  fi
  echo "compose-ok"
  exit 0
fi

if [ "$1" = "image" ] || [ "$1" = "builder" ]; then
  echo "Total reclaimed space: 0B"
  exit 0
fi

echo "fake docker: unexpected $*" >&2
exit 2
'''


class _ApiHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not self.path.startswith("/api/data"):
            self.send_error(404)
            return
        payload = {"version": self.server.api_version, "build_time": "test"}
        body = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        return


class DeployScriptTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.bin_dir = self.base / "bin"
        self.docker_bin = self.base / "docker-bin"
        self.nas_dir = self.base / "nas"
        self.bin_dir.mkdir()
        self.docker_bin.mkdir()
        self.nas_dir.mkdir()
        self.ssh_log = self.base / "ssh.log"
        self.docker_log = self.base / "docker.log"
        self.compose_count = self.base / "compose.count"
        self._write_exec(self.bin_dir / "ssh", FAKE_SSH)
        self._write_exec(self.docker_bin / "docker", FAKE_DOCKER)
        self.version = local_version()
        self.httpd = None
        self.api_url = "http://127.0.0.1:1/api/data"

    def tearDown(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()

    def _write_exec(self, path: Path, content: str) -> None:
        path.write_text(content, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def _start_api(self, version: str) -> None:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _ApiHandler)
        httpd.api_version = version
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.httpd = httpd
        host, port = httpd.server_address
        self.api_url = f"http://{host}:{port}/api/data"

    def _env(self, **extra: str) -> dict[str, str]:
        env = os.environ.copy()
        env["PATH"] = f"{self.bin_dir}{os.pathsep}{env.get('PATH', '')}"
        env["DEPLOY_SSH_HOST"] = "fake-nas"
        env["DEPLOY_API_URL"] = self.api_url
        env["DEPLOY_RETRY_WAIT"] = "0"
        env["DEPLOY_HEALTH_TIMEOUT"] = "3"
        env["DEPLOY_HEALTH_INTERVAL"] = "1"
        env["FAKE_SSH_LOG"] = str(self.ssh_log)
        env["FAKE_DOCKER_LOG"] = str(self.docker_log)
        env["FAKE_DOCKER_BIN"] = str(self.docker_bin)
        env["FAKE_NAS_DIR"] = str(self.nas_dir)
        env["FAKE_COMPOSE_COUNT"] = str(self.compose_count)
        env["FAKE_COMPOSE_FAILS"] = extra.pop("FAKE_COMPOSE_FAILS", "0")
        env.update(extra)
        return env

    def _run(self, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", str(DEPLOY)],
            cwd=ROOT,
            env=self._env(**extra),
            text=True,
            capture_output=True,
            timeout=30,
        )

    def _ssh_commands(self) -> list[str]:
        if not self.ssh_log.exists():
            return []
        chunks = self.ssh_log.read_text(encoding="utf-8").split("\n---\n")
        return [c.strip() for c in chunks if c.strip()]

    def _docker_log(self) -> str:
        if not self.docker_log.exists():
            return ""
        return self.docker_log.read_text(encoding="utf-8")

    def test_tar_file_list_unchanged(self):
        text = DEPLOY.read_text(encoding="utf-8")
        self.assertIn(
            "Dockerfile compose.yaml .dockerignore docker-entrypoint.sh pyproject.toml uv.lock .python-version",
            text,
        )
        self.assertIn("README.md config.toml gas_meter", text)
        self.assertNotIn("config/", text.split("tar --no-xattrs", 1)[1].split("ssh", 1)[0])

    def test_success_prints_updated_and_version(self):
        self._start_api(self.version)
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(f"已更新 {self.version}", result.stdout)
        self.assertNotIn("部署失敗", result.stdout)
        self.assertIn("compose-ok", result.stdout)
        self.assertIn("compose-line-40", result.stdout)
        self.assertNotIn("compose-line-1\n", result.stdout)
        self.assertEqual(self.compose_count.read_text(encoding="utf-8").strip(), "1")
        cmds = self._ssh_commands()
        self.assertTrue(any("tar -xzf -" in c and "docker compose" not in c for c in cmds))
        compose_cmds = [c for c in cmds if "docker compose" in c]
        self.assertEqual(len(compose_cmds), 1)
        self.assertIn("BUILD_TIME=", compose_cmds[0])
        self.assertIn("PATH=", compose_cmds[0])
        self.assertIn("out=$(", compose_cmds[0])
        self.assertNotIn("| tail -3", compose_cmds[0].split("docker compose up -d --build", 1)[1][:40])
        log = self._docker_log()
        self.assertIn("BUILD_TIME:", log)
        self.assertRegex(log, r"BUILD_TIME:\d{4}-\d{2}-\d{2} \d{2}:\d{2}")
        self.assertIn(str(self.docker_bin), log)
        self.assertIn("ARGS:image prune", log)
        self.assertIn("ARGS:builder prune", log)
        self.assertTrue((self.nas_dir / "gas_meter" / "__init__.py").exists())
        self.assertFalse((self.nas_dir / "config").exists())
        self.assertFalse((self.nas_dir / "data").exists())
        self.assertFalse((self.nas_dir / "templates").exists())
        self.assertFalse((self.nas_dir / ".env").exists())

    def test_retry_then_success(self):
        self._start_api(self.version)
        result = self._run(FAKE_COMPOSE_FAILS="1")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("建置失敗（第 1/3 次）", result.stdout)
        self.assertIn("TLS handshake timeout", result.stdout)
        self.assertIn("compose-line-12", result.stdout)
        self.assertNotIn("compose-line-11\n", result.stdout)
        self.assertIn(f"已更新 {self.version}", result.stdout)
        self.assertEqual(self.compose_count.read_text(encoding="utf-8").strip(), "2")
        cmds = self._ssh_commands()
        tar_cmds = [c for c in cmds if "tar -xzf -" in c]
        compose_cmds = [c for c in cmds if "docker compose" in c]
        self.assertEqual(len(tar_cmds), 1)
        self.assertEqual(len(compose_cmds), 2)

    def test_three_failures_keep_old_version_message(self):
        self._start_api(self.version)
        result = self._run(FAKE_COMPOSE_FAILS="99")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("部署失敗，NAS 仍在跑舊版", result.stdout)
        self.assertNotIn("已更新", result.stdout)
        self.assertIn("TLS handshake timeout", result.stdout)
        self.assertIn("compose-line-12", result.stdout)
        self.assertNotIn("compose-line-11\n", result.stdout)
        self.assertEqual(self.compose_count.read_text(encoding="utf-8").strip(), "3")
        cmds = self._ssh_commands()
        self.assertEqual(len([c for c in cmds if "tar -xzf -" in c]), 1)
        self.assertEqual(len([c for c in cmds if "docker compose" in c]), 3)
        self.assertFalse(any("prune" in c for c in cmds))
        self.assertNotIn("ARGS:image prune", self._docker_log())
        self.assertNotIn("ARGS:builder prune", self._docker_log())

    def test_version_mismatch_is_error(self):
        self._start_api("0.0.0")
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("部署失敗：儀表板版本是 0.0.0", result.stdout)
        self.assertIn(f"本機是 {self.version}", result.stdout)
        self.assertNotIn("已更新", result.stdout)

    def test_health_timeout_is_error(self):
        result = self._run()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("秒內無法確認儀表板版本", result.stdout)
        self.assertIn(self.version, result.stdout)
        self.assertNotIn("已更新", result.stdout)

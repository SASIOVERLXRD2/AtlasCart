"""在独立目录和临时端口验证启动脚本，不触碰演示数据或现有服务。"""
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class LauncherTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.front, self.back = free_port(), free_port()
        while self.back == self.front:
            self.back = free_port()
        for name in ('backend', 'frontend'):
            shutil.copytree(ROOT / name, self.root / name, ignore=shutil.ignore_patterns('__pycache__'))
        script = (ROOT / 'start.command').read_text().replace('5166', str(self.front)).replace('8188', str(self.back))
        (self.root / 'start.command').write_text(script)
        serve = self.root / 'frontend' / 'serve.py'
        serve.write_text(serve.read_text().replace('5166', str(self.front)))
        self.env = dict(os.environ, PYTHON=sys.executable, ATLAS_SKIP_BROWSER='1', ATLASCART_DB=str(self.root / 'shop.db'))

    def tearDown(self):
        self.temp.cleanup()

    def assert_ports_free(self):
        for port in (self.front, self.back):
            with socket.socket() as sock:
                self.assertNotEqual(sock.connect_ex(('127.0.0.1', port)), 0)

    def test_start_and_ctrl_c_cleanup(self):
        process = subprocess.Popen(['bash', str(self.root / 'start.command')], cwd='/', env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            for _ in range(100):
                try:
                    for port, path in ((self.back, '/api/v1/health'), (self.front, '/')):
                        with opener.open(f'http://127.0.0.1:{port}{path}', timeout=.2) as response:
                            self.assertEqual(response.status, 200)
                    with opener.open(f'http://127.0.0.1:{self.front}/app.js', timeout=.2) as response:
                        self.assertEqual(response.read().decode(), (self.root / 'frontend' / 'app.js').read_text())
                    break
                except OSError:
                    if process.poll() is not None:
                        self.fail(process.communicate()[0])
                    time.sleep(.1)
            else:
                self.fail('服务未在规定时间内启动')
            readable, _, _ = select.select([process.stdout], [], [], 5)
            self.assertTrue(readable, '脚本未报告启动就绪')
            ready_line = process.stdout.readline()
            self.assertIn('前后端已启动', ready_line)
            process.send_signal(signal.SIGINT)
            output = process.communicate(timeout=6)[0]
            self.assertEqual(process.returncode, 130)
        finally:
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=6)
        self.assert_ports_free()

    def test_port_conflict_keeps_existing_listener(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', self.front))
            listener.listen()
            result = subprocess.run(['bash', str(self.root / 'start.command')], cwd='/', env=self.env,
                                    capture_output=True, text=True, timeout=6)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f'端口 {self.front}', result.stderr)
            with socket.socket() as client:
                self.assertEqual(client.connect_ex(('127.0.0.1', self.front)), 0)
        self.assert_ports_free()

    def test_start_failure_cleans_other_service(self):
        (self.root / 'frontend' / 'serve.py').write_text('raise SystemExit(7)\n')
        result = subprocess.run(['bash', str(self.root / 'start.command')], cwd='/', env=self.env,
                                capture_output=True, text=True, timeout=8)
        self.assertEqual(result.returncode, 1)
        self.assertIn('启动失败', result.stderr)
        self.assert_ports_free()



if __name__ == '__main__':
    unittest.main(verbosity=2)

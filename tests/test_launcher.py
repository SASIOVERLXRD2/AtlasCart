"""在独立目录和临时端口验证启动脚本，不触碰演示数据或现有服务。"""
import codecs
import os
import re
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


@unittest.skipIf(os.name == 'nt', 'POSIX launcher tests run on macOS/Linux')
class LauncherTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.front, self.back = free_port(), free_port()
        while self.back == self.front:
            self.back = free_port()
        for name in ('backend', 'frontend'):
            shutil.copytree(ROOT / name, self.root / name, ignore=shutil.ignore_patterns('__pycache__'))
        script = (ROOT / 'start.command').read_text(encoding='utf-8').replace('5166', str(self.front)).replace('8188', str(self.back))
        (self.root / 'start.command').write_text(script, encoding='utf-8')
        serve = self.root / 'frontend' / 'serve.py'
        serve.write_text(serve.read_text(encoding='utf-8').replace('5166', str(self.front)), encoding='utf-8')
        self.env = dict(os.environ, PYTHON=sys.executable, ATLAS_SKIP_BROWSER='1', ATLASCART_DB=str(self.root / 'shop.db'))

    def tearDown(self):
        self.temp.cleanup()

    def assert_ports_free(self):
        for port in (self.front, self.back):
            with socket.socket() as sock:
                self.assertNotEqual(sock.connect_ex(('127.0.0.1', port)), 0)

    def test_start_and_ctrl_c_cleanup(self):
        process = subprocess.Popen(['bash', str(self.root / 'start.command')], cwd='/', env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8')
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            for _ in range(100):
                try:
                    for port, path in ((self.back, '/api/v1/health'), (self.front, '/')):
                        with opener.open(f'http://127.0.0.1:{port}{path}', timeout=.2) as response:
                            self.assertEqual(response.status, 200)
                    with opener.open(f'http://127.0.0.1:{self.front}/app.js', timeout=.2) as response:
                        self.assertEqual(response.read().decode('utf-8'), (self.root / 'frontend' / 'app.js').read_text(encoding='utf-8'))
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
            process.communicate(timeout=6)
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
                                    capture_output=True, text=True, encoding='utf-8', timeout=6)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f'端口 {self.front}', result.stderr)
            with socket.socket() as client:
                self.assertEqual(client.connect_ex(('127.0.0.1', self.front)), 0)
        self.assert_ports_free()

    def test_start_failure_cleans_other_service(self):
        (self.root / 'frontend' / 'serve.py').write_text('raise SystemExit(7)\n', encoding='utf-8')
        result = subprocess.run(['bash', str(self.root / 'start.command')], cwd='/', env=self.env,
                                capture_output=True, text=True, encoding='utf-8', timeout=8)
        self.assertEqual(result.returncode, 1)
        self.assertIn('启动失败', result.stderr)
        self.assert_ports_free()


class WindowsLauncherContractTest(unittest.TestCase):
    def test_batch_wrappers_are_ascii_crlf_and_delegate(self):
        entry = (ROOT / '一键启动前后端.bat').read_bytes()
        wrapper = (ROOT / 'start.bat').read_bytes()
        for raw in (entry, wrapper):
            self.assertFalse(raw.startswith(codecs.BOM_UTF8))
            raw.decode('ascii')
            self.assertIn(b'\r\n', raw)
            self.assertNotIn(b'\n', raw.replace(b'\r\n', b''))
        self.assertIn('call "%~dp0start.bat" %*', entry.decode('ascii'))
        wrapper_text = wrapper.decode('ascii')
        self.assertIn('-NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%start.ps1"', wrapper_text)
        self.assertIn('ATLAS_SKIP_BROWSER', wrapper_text)
        self.assertIn('ATLAS_SKIP_PAUSE', wrapper_text)

    def test_powershell_launcher_encoding_and_contracts(self):
        raw = (ROOT / 'start.ps1').read_bytes()
        self.assertTrue(raw.startswith(codecs.BOM_UTF8), 'Windows PowerShell 5.1 需要 UTF-8 BOM 以正确解析中文')
        self.assertIn(b'\r\n', raw)
        self.assertNotIn(b'\n', raw.replace(b'\r\n', b''))
        text = raw.decode('utf-8-sig')
        for token in (
            '8188',
            '5166',
            '.venv\\Scripts\\python.exe',
            'ATLAS_SKIP_BROWSER',
            '需要 Python 3.10 或更新版本。',
            '端口 8188 已被其他服务占用，未检测到 AtlasCart 后端。',
            '端口 5166 已被其他服务占用，未检测到 AtlasCart 前端。',
            '启动失败，服务日志如下：',
            '前后端已启动',
            '已检测到 AtlasCart 服务，复用现有进程',
            'Stop-ProcessTree',
        ):
            self.assertIn(token, text)
        # Validate every embedded Python snippet in start.ps1 compiles cleanly.
        snippets = re.findall(r"@'\r?\n(.*?)\r?\n'@", text, flags=re.DOTALL)
        self.assertGreaterEqual(len(snippets), 4)
        for index, snippet in enumerate(snippets):
            compile(snippet.replace('\r\n', '\n'), f'start.ps1#snippet-{index}', 'exec')
        for var in ('backendRunner', 'frontendRunner'):
            match = re.search(rf'\${var} = "([^"]+)"', text)
            self.assertIsNotNone(match, f'missing ${var}')
            compile(match.group(1), f'start.ps1#${var}', 'exec')

    def test_embedded_frontend_log_runner_captures_output(self):
        text = (ROOT / 'start.ps1').read_text(encoding='utf-8-sig')
        match = re.search(r'\$frontendRunner = "([^"]+)"', text)
        self.assertIsNotNone(match)
        runner = match.group(1)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            log_file = root / 'frontend.log'
            target = root / 'dummy.py'
            target.write_text('import sys\nprint("hello-stdout")\nprint("hello-stderr", file=sys.stderr)\n', encoding='utf-8')
            result = subprocess.run([sys.executable, '-u', '-c', runner, str(log_file), str(target)],
                                    capture_output=True, text=True, encoding='utf-8', timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            logged = log_file.read_text(encoding='utf-8')
            self.assertIn('hello-stdout', logged)
            self.assertIn('hello-stderr', logged)


@unittest.skipUnless(os.name == 'nt', 'Windows launcher runtime tests run on Windows')
class WindowsLauncherRuntimeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.front, self.back = free_port(), free_port()
        while self.back == self.front:
            self.back = free_port()
        for name in ('backend', 'frontend'):
            shutil.copytree(ROOT / name, self.root / name, ignore=shutil.ignore_patterns('__pycache__'))
        for name in ('start.bat', '一键启动前后端.bat'):
            shutil.copy2(ROOT / name, self.root / name)
        ps1 = (ROOT / 'start.ps1').read_text(encoding='utf-8-sig').replace('5166', str(self.front)).replace('8188', str(self.back))
        (self.root / 'start.ps1').write_bytes(codecs.BOM_UTF8 + ps1.replace('\r\n', '\n').replace('\n', '\r\n').encode('utf-8'))
        serve = self.root / 'frontend' / 'serve.py'
        serve.write_text(serve.read_text(encoding='utf-8').replace('5166', str(self.front)), encoding='utf-8')
        self.env = dict(os.environ, PYTHON=sys.executable, ATLAS_SKIP_BROWSER='1', ATLAS_SKIP_PAUSE='1',
                        ATLASCART_DB=str(self.root / 'shop.db'))

    def tearDown(self):
        self.temp.cleanup()

    def assert_ports_free(self):
        for port in (self.front, self.back):
            with socket.socket() as sock:
                self.assertNotEqual(sock.connect_ex(('127.0.0.1', port)), 0)

    def test_port_conflict_keeps_existing_listener(self):
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', self.front))
            listener.listen()
            result = subprocess.run(['cmd', '/c', str(self.root / 'start.bat')], cwd=str(self.root.parent), env=self.env,
                                    capture_output=True, text=True, encoding='utf-8', timeout=15)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f'端口 {self.front}', result.stderr)
            with socket.socket() as client:
                self.assertEqual(client.connect_ex(('127.0.0.1', self.front)), 0)
        self.assert_ports_free()

    def test_start_failure_cleans_other_service(self):
        (self.root / 'frontend' / 'serve.py').write_text('raise SystemExit(7)\n', encoding='utf-8')
        result = subprocess.run(['cmd', '/c', str(self.root / 'start.bat')], cwd=str(self.root.parent), env=self.env,
                                capture_output=True, text=True, encoding='utf-8', timeout=20)
        self.assertEqual(result.returncode, 1)
        self.assertIn('启动失败', result.stderr)
        self.assert_ports_free()


if __name__ == '__main__':
    unittest.main(verbosity=2)

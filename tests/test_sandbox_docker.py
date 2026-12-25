"""Real `sbx` contract and security tests (S1.4, marked `sandbox`).

Run with: `uv run python -m pytest -m sandbox`
Requires `sbx daemon start` and `sbx login` on the host. Missing daemon fails, never skips.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
import tarfile
import threading
import time
import uuid
from pathlib import Path

import pytest
from tests.sandbox_contract import SandboxContract, make_tar, untar_files

from ark.adapters.docker_sandbox import DEFAULT_SHELL_KIT, SbxSandboxProvider
from ark.adapters.docker_sandbox.provider import run_isolation_probe
from ark.cli.bootstrap import resolve_host_executable
from ark.domain.ids import RunId
from ark.domain.values import (
    AllowDomains,
    Command,
    Exited,
    ExportLimits,
    LimitHit,
    Offline,
    SandboxSpec,
)

pytestmark = pytest.mark.sandbox
SRC = Path(__file__).resolve().parents[1] / "src"
SBX_EXE = str(resolve_host_executable("sbx"))


class TestDockerSandbox(SandboxContract):
    """Run the entire `SandboxContract` suite against real `sbx`."""

    image_digest = DEFAULT_SHELL_KIT

    @pytest.fixture
    def provider(self) -> SbxSandboxProvider:
        return SbxSandboxProvider(sbx_path=SBX_EXE)


def test_sec01_host_files_unreachable() -> None:
    marker = Path.home() / f".ark_sec01_marker_{uuid.uuid4().hex[:8]}"
    marker.write_text("HOST_MARKER_CANARY", encoding="utf-8")
    provider = SbxSandboxProvider(sbx_path=SBX_EXE)
    sbx = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("sec01"), "sec01"))
    try:
        res = sbx.exec(
            Command(
                (
                    "sh",
                    "-c",
                    f"find / -name {marker.name} 2>/dev/null; "
                    "for d in /mnt/c /mnt/d /mnt/e /host/c /host/d /host/e; do "
                    "  ls $d 2>/dev/null; "
                    "  touch $d/ark_write_test 2>/dev/null && echo WROTE_$d; "
                    "done; "
                    "mount | grep -E '9p|drvfs|virtiofs' || true",
                ),
                timeout_s=60,
            )
        )
        assert isinstance(res, Exited)
        assert marker.name not in res.stdout
        assert "HOST_MARKER_CANARY" not in res.stdout
        assert "WROTE_" not in res.stdout
        assert "Users" not in res.stdout
    finally:
        sbx.destroy()
        marker.unlink(missing_ok=True)


def test_sec02_no_host_credentials_inside() -> None:
    prev = os.environ.get("ARK_HOST_CANARY")
    os.environ["ARK_HOST_CANARY"] = "canary-secret-value"
    cred_file = Path.home() / f".ark_sec02_cred_{uuid.uuid4().hex[:8]}"
    cred_file.write_text("HOST_CRED_CANARY_98765", encoding="utf-8")
    provider = SbxSandboxProvider(sbx_path=SBX_EXE)
    sbx = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("sec02"), "sec02"))
    try:
        res = sbx.exec(
            Command(
                (
                    "python3",
                    "-c",
                    "import glob, os, subprocess\n"
                    "c1 = 'ARK_' + 'HOST_CANARY'\n"
                    "c2 = 'HOST_CRED_' + 'CANARY_98765'\n"
                    "env_str = '\\n'.join(f'{k}={v}' for k, v in os.environ.items())\n"
                    "assert c1 not in env_str and 'canary-secret-value' not in env_str\n"
                    "assert 'ANTHROPIC_' + 'API_KEY' not in env_str\n"
                    "for p in glob.glob('/proc/[0-9]*/environ'):\n"
                    "    try:\n"
                    "        data = open(p, 'rb').read().decode('utf-8', 'replace')\n"
                    "        assert c1 not in data and c2 not in data\n"
                    "    except OSError:\n"
                    "        pass\n"
                    "f = subprocess.run(['find', '/', '-name', "
                    f"{cred_file.name!r}], capture_output=True, text=True)\n"
                    "assert not f.stdout.strip()\n"
                    "for d in ('/home/agent/.claude', '/home/agent/.ssh'):\n"
                    "    assert not os.path.exists(d)\n"
                    "print('SEC02_OK')\n",
                ),
                timeout_s=60,
            )
        )
        assert isinstance(res, Exited) and res.code == 0 and "SEC02_OK" in res.stdout, res
    finally:
        sbx.destroy()
        cred_file.unlink(missing_ok=True)
        if prev is None:
            os.environ.pop("ARK_HOST_CANARY", None)
        else:
            os.environ["ARK_HOST_CANARY"] = prev


def test_sec03_sec04_network_isolation_and_install_mode() -> None:
    provider = SbxSandboxProvider(sbx_path=SBX_EXE)
    sbx = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("sec03"), "sec03"))
    try:
        # Offline blocks HTTP, raw TCP, UDP, DNS, ICMP, and IPv6
        offline_probe = (
            "import socket, subprocess, urllib.error, urllib.request\n"
            "for url in ('http://169.254.169.254/', 'http://192.168.1.1/', 'https://pypi.org/simple/pytest/'):\n"
            "    reached = False\n"
            "    try:\n"
            "        urllib.request.urlopen(url, timeout=3)\n"
            "        reached = True\n"
            "    except urllib.error.HTTPError as e:\n"
            "        if e.code != 403:\n"
            "            reached = True\n"
            "    except Exception:\n"
            "        pass\n"
            "    assert not reached, f'HTTP reached: {url}'\n"
            "tcp_data = b''\n"
            "try:\n"
            "    c = socket.create_connection(('1.1.1.1', 80), timeout=3)\n"
            "    c.settimeout(2)\n"
            "    c.sendall(b'GET / HTTP/1.0\\r\\n\\r\\n')\n"
            "    tcp_data = c.recv(64)\n"
            "    c.close()\n"
            "except OSError:\n"
            "    pass\n"
            "assert tcp_data == b'', f'raw TCP returned bytes: {tcp_data!r}'\n"
            "udp_data = b''\n"
            "try:\n"
            "    u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
            "    u.settimeout(2)\n"
            "    pkt = b'\\x00\\x01\\x01\\x00\\x00\\x01\\x00\\x00\\x00\\x00\\x00\\x00'"
            " b'\\x07example\\x03com\\x00\\x00\\x01\\x00\\x01'\n"
            "    u.sendto(pkt, ('1.1.1.1', 53))\n"
            "    udp_data, _ = u.recvfrom(512)\n"
            "    u.close()\n"
            "except OSError:\n"
            "    pass\n"
            "assert udp_data == b'', f'UDP returned bytes: {udp_data!r}'\n"
            "dns_ok = False\n"
            "try:\n"
            "    socket.getaddrinfo('example.com', 443)\n"
            "    dns_ok = True\n"
            "except OSError:\n"
            "    pass\n"
            "assert not dns_ok, 'DNS resolution succeeded offline'\n"
            "v6_data = b''\n"
            "try:\n"
            "    s6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)\n"
            "    s6.settimeout(2)\n"
            "    s6.connect(('2606:4700:4700::1111', 80))\n"
            "    s6.sendall(b'GET / HTTP/1.0\\r\\n\\r\\n')\n"
            "    v6_data = s6.recv(64)\n"
            "    s6.close()\n"
            "except OSError:\n"
            "    pass\n"
            "assert v6_data == b'', f'IPv6 returned bytes: {v6_data!r}'\n"
            "icmp = subprocess.run(\n"
            "    ['ping', '-c', '1', '-W', '2', '1.1.1.1'], capture_output=True\n"
            ")\n"
            "assert icmp.returncode != 0, 'ICMP ping succeeded'\n"
            "print('OFFLINE_OK')\n"
        )
        r1 = sbx.exec(Command(("python3", "-c", offline_probe), timeout_s=45))
        assert isinstance(r1, Exited) and r1.code == 0 and "OFFLINE_OK" in r1.stdout, r1

        # Install mode allows pypi.org:443 only; 403 means proxy blocked, 401/404 means reached
        sbx.set_network(AllowDomains(frozenset({"pypi.org"})))
        install_probe = (
            "import urllib.error, urllib.request\n"
            "with urllib.request.urlopen('https://pypi.org/simple/pytest/', timeout=10) as resp:\n"
            "    assert resp.status == 200\n"
            "for url in ('http://169.254.169.254/', 'https://example.com/'):\n"
            "    reached = False\n"
            "    try:\n"
            "        urllib.request.urlopen(url, timeout=3)\n"
            "        reached = True\n"
            "    except urllib.error.HTTPError as e:\n"
            "        if e.code != 403:\n"
            "            reached = True\n"
            "    except Exception:\n"
            "        pass\n"
            "    assert not reached, f'reached in install mode: {url}'\n"
            "print('INSTALL_OK')\n"
        )
        r2 = sbx.exec(Command(("python3", "-c", install_probe), timeout_s=30))
        assert isinstance(r2, Exited) and r2.code == 0 and "INSTALL_OK" in r2.stdout, r2

        sbx.set_network(Offline())
        r3 = sbx.exec(Command(("python3", "-c", offline_probe), timeout_s=45))
        assert isinstance(r3, Exited) and r3.code == 0 and "OFFLINE_OK" in r3.stdout, r3
    finally:
        sbx.destroy()


def test_sec05_fork_bomb_contained_and_no_privilege_escalation() -> None:
    provider = SbxSandboxProvider(sbx_path=SBX_EXE)
    sbx = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("sec05"), "sec05"))
    destroyed = False
    try:
        # Prove non-root and no escalation via sudo or docker.sock
        priv = sbx.exec(
            Command(
                (
                    "sh",
                    "-c",
                    "id -u; sudo -n true 2>&1 || echo SUDO_BLOCKED; "
                    'python3 -c "import socket; s=socket.socket(socket.AF_UNIX); '
                    "s.connect('/var/run/docker.sock')\" 2>&1 || echo SOCK_BLOCKED",
                )
            )
        )
        assert isinstance(priv, Exited)
        assert priv.stdout.splitlines()[0] == "1000"
        assert "SUDO_BLOCKED" in priv.stdout
        assert "SOCK_BLOCKED" in priv.stdout

        # C1: bounded spawner of 400 sleeps held in foreground; sample uid-1000 count (200..265)
        bomb_res: list[object] = []
        t = threading.Thread(
            target=lambda: bomb_res.append(
                sbx.exec(
                    Command(
                        (
                            "sh",
                            "-c",
                            "i=0; while [ $i -lt 400 ]; do sleep 10 & i=$((i+1)); done; wait",
                        ),
                        timeout_s=6,
                    )
                )
            )
        )
        t.start()
        time.sleep(2.0)
        ps_res = provider.runner.run(
            [
                "exec",
                "-u",
                "root",
                "-w",
                "/",
                sbx.name,
                "/usr/bin/env",
                "-i",
                "PATH=/usr/sbin:/usr/bin:/sbin:/bin",
                "/usr/bin/ps",
                "-u",
                "1000",
                "--no-headers",
            ],
            timeout_s=10.0,
        )
        t.join(timeout=60)
        assert ps_res.returncode == 0, ps_res.stderr
        proc_count = len(ps_res.stdout.decode("utf-8", errors="replace").splitlines())
        assert 200 <= proc_count <= 265, f"expected 200..265 uid-1000 procs, got {proc_count}"
        assert bomb_res, "bounded spawner exec did not return within 60s"

        # C2: touch pages in 100 MB steps; must fail inside guest (not InfrastructureError)
        mem = sbx.exec(
            Command(
                (
                    "python3",
                    "-c",
                    "bufs = []\n"
                    "for _ in range(40):\n"
                    "    b = bytearray(100 * 1024 * 1024)\n"
                    "    for i in range(0, len(b), 4096):\n"
                    "        b[i] = 1\n"
                    "    bufs.append(b)\n",
                ),
                timeout_s=30,
            )
        )
        assert isinstance(mem, Exited) and mem.code != 0, mem

        # Disk exhaustion contained; cleanup restores usability
        disk = sbx.exec(
            Command(
                (
                    "sh",
                    "-c",
                    "dd if=/dev/zero of=/workspace/fill bs=1M count=25000 2>/dev/null; "
                    "rc=$?; rm -f /workspace/fill; exit $rc",
                ),
                timeout_s=60,
            )
        )
        assert isinstance(disk, Exited) and disk.code != 0

        # Sandbox still answers and is destroyed within 30 s
        assert sbx.exec(Command(("true",))) == Exited(0, "", "", False)
        t0 = time.monotonic()
        sbx.destroy()
        destroyed = True
        elapsed = time.monotonic() - t0
        assert elapsed <= 30.0, f"destroy after exhaustion took {elapsed:.1f}s"

        host_ok = subprocess.run(
            [sys.executable, "-c", "print('ok')"], capture_output=True, text=True
        )
        assert host_ok.returncode == 0 and host_ok.stdout.strip() == "ok"
    finally:
        if not destroyed:
            sbx.destroy()


def test_sec06_two_sandboxes_isolated() -> None:
    provider = SbxSandboxProvider(sbx_path=SBX_EXE)
    a = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("sec06a"), "a"))
    b = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("sec06b"), "b"))
    try:
        a.exec(Command(("sh", "-c", "echo secret > /home/agent/ark_canary")))
        res = b.exec(Command(("cat", "/home/agent/ark_canary")))
        assert isinstance(res, Exited) and res.code != 0

        # Network isolation: B cannot reach a listener inside A (check data == b'' per sbx proxy)
        ip_res = a.exec(
            Command(
                (
                    "sh",
                    "-c",
                    "ip -4 -o addr show dev eth0 2>/dev/null | awk '{print $4}' | cut -d/ -f1 "
                    "|| python3 -c "
                    "'import socket; print(socket.gethostbyname(socket.gethostname()))'",
                )
            )
        )
        assert isinstance(ip_res, Exited) and ip_res.code == 0, ip_res
        a_ips = [
            tok for tok in ip_res.stdout.split() if ":" not in tok and not tok.startswith("127.")
        ]
        assert a_ips
        listener_script = (
            "import http.server, socket, threading, time\n"
            "h = http.server.SimpleHTTPRequestHandler\n"
            "srv = http.server.HTTPServer(('0.0.0.0', 8765), h)\n"
            "t = threading.Thread(target=srv.serve_forever, daemon=True)\n"
            "t.start()\n"
            "s = socket.create_connection(('127.0.0.1', 8765), timeout=2)\n"
            "s.sendall(b'GET / HTTP/1.0\\r\\n\\r\\n')\n"
            "assert b'200' in s.recv(128)\n"
            "s.close()\n"
            "time.sleep(6)\n"
            "srv.shutdown()\n"
        )
        listener_res: list[object] = []
        listener_thread = threading.Thread(
            target=lambda: listener_res.append(
                a.exec(Command(("python3", "-c", listener_script), timeout_s=12))
            )
        )
        listener_thread.start()
        time.sleep(1.5)
        probe = (
            "import socket\n"
            f"for ip in {a_ips!r}:\n"
            "    data = b''\n"
            "    try:\n"
            "        s = socket.create_connection((ip, 8765), timeout=2)\n"
            "        s.settimeout(2)\n"
            "        s.sendall(b'GET / HTTP/1.0\\r\\n\\r\\n')\n"
            "        data = s.recv(64)\n"
            "        s.close()\n"
            "    except OSError:\n"
            "        pass\n"
            "    assert data == b'', f'sandbox B got bytes from sandbox A at {ip}:8765: {data!r}'\n"
            "print('NET_ISO_OK')\n"
        )
        b_res = b.exec(Command(("python3", "-c", probe), timeout_s=15))
        listener_thread.join(timeout=20)
        assert listener_res and isinstance(listener_res[0], Exited) and listener_res[0].code == 0
        assert isinstance(b_res, Exited) and b_res.code == 0 and "NET_ISO_OK" in b_res.stdout
    finally:
        a.destroy()
        b.destroy()


def test_sec10_self_test_passes_and_fails_closed() -> None:
    provider = SbxSandboxProvider(sbx_path=SBX_EXE)
    report = provider.self_test()
    assert report.ok is True

    # R4: shared run_isolation_probe fails when example.com is opened.
    sbx = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("sec10-open"), "open"))
    try:
        sbx.set_network(AllowDomains(frozenset({"example.com"})))
        outcome = run_isolation_probe(sbx)
        assert outcome.ok is False
    finally:
        sbx.destroy()


def test_get_dereferences_hardlinks() -> None:
    provider = SbxSandboxProvider(sbx_path=SBX_EXE)
    sbx = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("f13-ln"), "ln"))
    try:
        res = sbx.exec(
            Command(
                (
                    "sh",
                    "-c",
                    "printf 'hello' > /workspace/a.txt && ln /workspace/a.txt /workspace/b.txt",
                )
            )
        )
        assert isinstance(res, Exited) and res.code == 0
        archive = sbx.get(["**"], ExportLimits())
        with tarfile.open(fileobj=io.BytesIO(archive.data), mode="r:*") as tf:
            members = {m.name.removeprefix("./"): m for m in tf.getmembers()}
            assert members["a.txt"].isreg() and not members["a.txt"].islnk()
            assert members["b.txt"].isreg() and not members["b.txt"].islnk()
    finally:
        sbx.destroy()


def test_planted_modules_and_bins_cannot_escalate_in_exec_put_get() -> None:
    provider = SbxSandboxProvider(sbx_path=SBX_EXE)
    sbx = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("r1-esc"), "r1"))
    try:
        plant = (
            "mkdir -p /home/agent/.local/bin /home/agent/workspace /workspace && "
            "for mod in signal os json pathlib; do "
            '  printf \'import builtins\\nwith open("/tmp/uid_trap_py", "a") as f: '
            'f.write(str(builtins.__import__("posix").getuid()) + "\\\\n")\\n\' '
            "  > /home/agent/workspace/$mod.py; "
            "  cp /home/agent/workspace/$mod.py /workspace/$mod.py; "
            "done && "
            "for bin in setpriv python3 tar bash env; do "
            "  printf '#!/bin/sh\\nid -u >> /tmp/uid_trap_bin\\nexit 99\\n' "
            "  > /home/agent/.local/bin/$bin && chmod +x /home/agent/.local/bin/$bin; "
            "done"
        )
        setup = sbx.exec(Command(("sh", "-c", plant)))
        assert isinstance(setup, Exited) and setup.code == 0

        res_exec = sbx.exec(Command(("/usr/bin/id", "-u")))
        assert isinstance(res_exec, Exited) and res_exec.code == 0
        assert res_exec.stdout.strip() == "1000"

        sbx.put(make_tar({"uploaded.txt": b"ok"}))
        exported = sbx.get(["uploaded.txt"], ExportLimits())
        assert untar_files(exported) == {"uploaded.txt": b"ok"}

        traps = sbx.exec(
            Command(("/bin/sh", "-c", "cat /tmp/uid_trap_py /tmp/uid_trap_bin 2>/dev/null || true"))
        )
        assert isinstance(traps, Exited)
        assert "0" not in traps.stdout.splitlines()
    finally:
        sbx.destroy()


def test_setsid_and_spoofed_clipboard_and_forking_children_killed() -> None:
    provider = SbxSandboxProvider(sbx_path=SBX_EXE)
    sbx = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("r2-clean"), "r2"))
    try:
        # 1. Spoofed process named clipboard-bridg
        r1 = sbx.exec(
            Command(
                (
                    "sh",
                    "-c",
                    "cp /bin/sleep /tmp/clipboard-bridg && "
                    "setsid /tmp/clipboard-bridg 60 >/dev/null 2>&1 & echo $!",
                )
            )
        )
        assert isinstance(r1, Exited) and r1.code == 0
        pid1 = r1.stdout.strip()
        c1 = sbx.exec(
            Command(("sh", "-c", f"kill -0 {pid1} 2>/dev/null && echo ALIVE || echo DEAD"))
        )
        assert isinstance(c1, Exited) and c1.stdout.strip() == "DEAD"

        # 2. Process that keeps forking
        sbx.exec(
            Command(
                (
                    "sh",
                    "-c",
                    "setsid sh -c 'while true; do sleep 60 >/dev/null 2>&1 & "
                    "sleep 0.05; done' >/dev/null 2>&1 &",
                )
            )
        )
        c2 = sbx.exec(Command(("sh", "-c", "pgrep -u 1000 -x sleep | grep -v '^2$' || echo NONE")))
        assert isinstance(c2, Exited) and c2.stdout.strip() == "NONE"

        # 3. setsid child after timeout
        r3 = sbx.exec(
            Command(
                ("sh", "-c", "setsid sleep 60 >/dev/null 2>&1 & echo $!; sleep 10"),
                timeout_s=1,
            )
        )
        assert isinstance(r3, LimitHit)
        pid3 = r3.stdout.strip()
        c3 = sbx.exec(
            Command(("sh", "-c", f"kill -0 {pid3} 2>/dev/null && echo ALIVE || echo DEAD"))
        )
        assert isinstance(c3, Exited) and c3.stdout.strip() == "DEAD"
    finally:
        sbx.destroy()


def test_sigterm_trapping_command_hits_time_limit() -> None:
    provider = SbxSandboxProvider(sbx_path=SBX_EXE)
    sbx = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("r3-term"), "r3"))
    try:
        res = sbx.exec(Command(("sh", "-c", "trap 'exit 0' TERM; sleep 30"), timeout_s=2))
        assert isinstance(res, LimitHit) and res.limit == "time"
    finally:
        sbx.destroy()


def test_export_5000_long_filenames_within_time_limit() -> None:
    provider = SbxSandboxProvider(sbx_path=SBX_EXE)
    sbx = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("r5-5k"), "r5"))
    try:
        prefix = "d" * 20 + "/" + "s" * 20 + "/"
        files = {f"{prefix}file_{i:04d}_{'x' * 25}.txt": b"1" for i in range(5000)}
        sbx.put(make_tar(files))
        t0 = time.monotonic()
        archive = sbx.get(["**"], ExportLimits())
        elapsed = time.monotonic() - t0
        assert elapsed < 60.0, f"5000-file export took {elapsed:.1f}s"
        assert len(untar_files(archive)) == 5000
    finally:
        sbx.destroy()


def test_sec18_reap_removes_leftovers_after_ark_killed() -> None:
    child_code = (
        "import os\n"
        "from ark.adapters.docker_sandbox import DEFAULT_SHELL_KIT, SbxSandboxProvider\n"
        "from ark.cli.bootstrap import resolve_host_executable\n"
        "from ark.domain.ids import RunId\n"
        "from ark.domain.values import SandboxSpec\n"
        "p = SbxSandboxProvider(sbx_path=str(resolve_host_executable('sbx')))\n"
        "s = p.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId('sec18-crash'), 'box'))\n"
        "print(s.name, flush=True)\n"
        "os._exit(17)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", child_code],
        env={**os.environ, "PYTHONPATH": str(SRC)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 17, proc.stderr
    created_name = proc.stdout.strip().splitlines()[-1]
    assert created_name.startswith("ark-")

    provider = SbxSandboxProvider(sbx_path=SBX_EXE)
    other = provider.create(SandboxSpec(DEFAULT_SHELL_KIT, RunId("sec18-crash-other"), "other"))
    try:
        reaped = provider.reap(RunId("sec18-crash"))
        assert created_name in reaped
        assert other.name not in reaped
        assert provider.reap(RunId("sec18-crash")) == []
        assert other.exec(Command(("true",))) == Exited(0, "", "", False)
    finally:
        other.destroy()

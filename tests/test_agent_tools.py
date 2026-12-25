"""Tests for ARK's sandbox tools, path validation, trimming, and roles (S2.3)."""

from __future__ import annotations

import io
import tarfile

import pytest

from ark.adapters.fake_sandbox import FakeSandboxProvider
from ark.agent.paths import PathRejected, check_case_collision, validate_sandbox_path
from ark.agent.roles import (
    IMPLEMENTING_TOOLS,
    NON_IMPLEMENTING_TOOLS,
    SessionKind,
    role_config,
)
from ark.agent.tools import (
    MAX_RUN_TIMEOUT_S,
    WORKING_TOOL_NAMES,
    SessionSignals,
    ToolContext,
    build_working_tools,
)
from ark.agent.trim import MAX_OUTPUT_BYTES, MAX_OUTPUT_LINES, trim_output
from ark.domain.ids import RunId
from ark.domain.values import Role, SandboxSpec, UntrustedArchive


def _tar(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for rel, data in files.items():
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            info.mode = 0o644
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _make_ctx(files: dict[str, bytes] | None = None) -> tuple[ToolContext, object]:
    provider = FakeSandboxProvider()
    sb = provider.create(
        SandboxSpec(image_digest="sha256:" + "0" * 64, run_id=RunId("r1"), label="b")
    )
    if files:
        sb.put(_tar(files))
    signals = SessionSignals()
    return ToolContext(sandbox=sb, signals=signals), sb


# --- path validation ---------------------------------------------------------


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        ".",
        "/",
        "/etc/passwd",
        "\\windows\\system32",
        "../secret.txt",
        "a/../../secret.txt",
        "a/../b.txt",
        "C:/Windows/win.ini",
        "c:\\temp\\x",
        "D:relative.txt",
        "//server/share/file",
        "\\\\server\\share\\file",
        "file.txt:stream",
        "a/b\x00c.txt",
        "trailing.",
        "trailing ",
        "dir./file.txt",
        "dir /file.txt",
        ".git",
        ".git/config",
        "sub/.GIT/HEAD",
        ".gitmodules",
        ".gitattributes",
        "CON",
        "con.txt",
        "NUL",
        "COM1",
        "LPT1.py",
    ],
)
def test_validate_sandbox_path_rejects_escapes_and_hostile_names(bad_path: str) -> None:
    with pytest.raises(PathRejected):
        validate_sandbox_path(bad_path)


def test_validate_sandbox_path_accepts_normal_paths_and_normalizes_separators() -> None:
    assert validate_sandbox_path("src/app.py") == "src/app.py"
    assert validate_sandbox_path("./src/app.py") == "src/app.py"
    assert validate_sandbox_path("src\\sub\\mod.py") == "src/sub/mod.py"


def test_case_collision_is_rejected() -> None:
    check_case_collision("src/New.py", {"src/other.py"})
    with pytest.raises(PathRejected, match="case"):
        check_case_collision("src/APP.py", {"src/app.py"})


def test_read_file_refuses_symlink_and_junction_archives() -> None:
    class _LinkSandbox:
        def __init__(self, member_type: bytes, linkname: str) -> None:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tf:
                info = tarfile.TarInfo(name="link")
                info.type = member_type
                info.linkname = linkname
                tf.addfile(info)
            self._data = buf.getvalue()

        def put(self, archive: bytes) -> None:
            raise AssertionError("must not write")

        def exec(self, cmd: object) -> object:
            raise AssertionError("must not exec")

        def get(self, include: object, limits: object) -> UntrustedArchive:
            del include, limits
            return UntrustedArchive(self._data)

        def set_network(self, policy: object) -> None:
            raise AssertionError("must not set_network")

        def destroy(self) -> None:
            return None

    for mtype in (tarfile.SYMTYPE, tarfile.LNKTYPE):
        ctx = ToolContext(sandbox=_LinkSandbox(mtype, "/etc/passwd"), signals=SessionSignals())  # type: ignore[arg-type]
        tools = {t.name: t for t in build_working_tools(ctx)}
        res = tools["read_file"].call({"path": "link"})
        assert res.ok is False
        assert "link" in res.text.lower() or "regular" in res.text.lower()


# --- trimming ----------------------------------------------------------------


def test_output_trimming_limits_lines_and_bytes_and_saves_full_text() -> None:
    ctx, _ = _make_ctx()
    long_lines = "\n".join(f"line-{i}" for i in range(MAX_OUTPUT_LINES + 50)) + "\n"
    trimmed = trim_output(long_lines, ctx.sandbox, label="run-lines")
    assert trimmed.trimmed is True
    assert trimmed.saved_path is not None
    assert trimmed.saved_path.startswith(".ark-output/")
    assert "read_file" in trimmed.text
    assert len(trimmed.text.splitlines()) <= MAX_OUTPUT_LINES + 5

    # Full text is saved inside the sandbox and readable with read_file.
    tools = {t.name: t for t in build_working_tools(ctx)}
    full = tools["read_file"].call({"path": trimmed.saved_path, "start_line": 201, "max_lines": 5})
    assert full.ok is True
    assert "line-200" in full.text

    # Over 8 KB on a single line is also trimmed.
    huge_line = "x" * (MAX_OUTPUT_BYTES + 500)
    trimmed_b = trim_output(huge_line, ctx.sandbox, label="run-bytes")
    assert trimmed_b.trimmed is True
    assert trimmed_b.saved_path is not None
    assert len(trimmed_b.text.encode("utf-8")) < len(huge_line.encode("utf-8"))

    # Small output is untouched and writes nothing.
    small = trim_output("ok\n", ctx.sandbox, label="small")
    assert small.trimmed is False
    assert small.saved_path is None
    assert small.text == "ok\n"


# --- all 8 working tools -----------------------------------------------------


def test_working_tools_end_to_end_over_fake_sandbox() -> None:
    ctx, _ = _make_ctx({"src/app.py": b"def greet(name):\n    return 'hi ' + name\n"})
    tools = {t.name: t for t in build_working_tools(ctx)}
    assert set(tools) == set(WORKING_TOOL_NAMES)

    # list_files
    listed = tools["list_files"].call({})
    assert listed.ok is True
    assert "src/app.py" in listed.text

    # search
    found = tools["search"].call({"pattern": "greet"})
    assert found.ok is True
    assert "src/app.py:1:" in found.text

    # write_file (including case-collision refusal)
    w_ok = tools["write_file"].call({"path": "src/util.py", "content": "X = 1\n"})
    assert w_ok.ok is True
    w_case = tools["write_file"].call({"path": "src/APP.py", "content": "bad\n"})
    assert w_case.ok is False
    assert "case" in w_case.text.lower()

    # edit_file (exact unique replacement)
    e_ok = tools["edit_file"].call(
        {"path": "src/app.py", "target": "'hi '", "replacement": "'hello '"}
    )
    assert e_ok.ok is True
    e_miss = tools["edit_file"].call(
        {"path": "src/app.py", "target": "MISSING", "replacement": "x"}
    )
    assert e_miss.ok is False
    r_after = tools["read_file"].call({"path": "src/app.py"})
    assert "hello" in r_after.text

    # run (uses fake-supported command)
    ran = tools["run"].call({"argv": ["cat", "src/util.py"]})
    assert ran.ok is True
    assert "X = 1" in ran.text

    # run with large output trims and saves full text
    big = tools["run"].call({"argv": ["seq", "1", "400"]})
    assert big.ok is True
    assert "read_file" in big.text
    assert ".ark-output/" in big.text

    # submit and dispute_test only record signals
    sub = tools["submit"].call({"summary": "done"})
    assert sub.ok is True
    disp = tools["dispute_test"].call({"test_name": "test_x", "reason": "spec says y"})
    assert disp.ok is True
    assert ctx.signals.submitted == ("done",)
    assert ctx.signals.disputes == (("test_x", "spec says y"),)


def test_working_tools_reject_path_escapes_without_writing() -> None:
    ctx, _ = _make_ctx({"ok.txt": b"safe\n"})
    tools = {t.name: t for t in build_working_tools(ctx)}
    for bad in ("../escape.txt", "/etc/passwd", "C:/win.ini", "\\\\srv\\share\\f"):
        assert tools["read_file"].call({"path": bad}).ok is False
        assert tools["write_file"].call({"path": bad, "content": "x"}).ok is False
        assert tools["edit_file"].call({"path": bad, "target": "a", "replacement": "b"}).ok is False


# --- roles -------------------------------------------------------------------


def test_role_tool_restrictions_give_non_implementing_roles_no_sandbox_tools() -> None:
    sandbox_tools = {"list_files", "search", "read_file", "write_file", "edit_file", "run"}
    assert set(IMPLEMENTING_TOOLS) == set(WORKING_TOOL_NAMES)
    assert set(NON_IMPLEMENTING_TOOLS).isdisjoint(sandbox_tools)
    assert "submit" in NON_IMPLEMENTING_TOOLS

    for kind in (
        SessionKind.RESEARCH,
        SessionKind.SPEC,
        SessionKind.DESIGN,
        SessionKind.PLAN,
        SessionKind.FAILURE_REVIEW,
    ):
        cfg = role_config(kind)
        assert cfg.role is Role.LEAD
        assert cfg.has_sandbox is False
        assert set(cfg.tools).isdisjoint(sandbox_tools)

    routine = role_config(SessionKind.ROUTINE_TASK)
    assert routine.role is Role.WORKER
    assert routine.has_sandbox is True
    assert routine.terse_output is True
    assert set(routine.tools) == set(IMPLEMENTING_TOOLS)

    hard = role_config(SessionKind.HARD_TASK)
    assert hard.role is Role.LEAD
    assert hard.has_sandbox is True
    assert set(hard.tools) == set(IMPLEMENTING_TOOLS)

    tests_cfg = role_config(SessionKind.ACCEPTANCE_TESTS)
    assert tests_cfg.role is Role.LEAD
    assert tests_cfg.has_sandbox is True
    assert set(tests_cfg.tools) == set(IMPLEMENTING_TOOLS)


# --- S2.3 review fixes --------------------------------------------------------


def test_list_files_and_search_hide_ark_output_and_skip_invalid_paths() -> None:
    ctx, _ = _make_ctx(
        {
            "src/good.py": b"hello world\n",
            ".ark-output/saved.txt": b"hello from trimmed output\n",
            "vendor/pkg/aux.js": b"hello reserved\n",
            "vendor/pkg/con.js": b"hello reserved 2\n",
        }
    )
    tools = {t.name: t for t in build_working_tools(ctx)}

    listed = tools["list_files"].call({})
    assert listed.ok is True
    assert "src/good.py" in listed.text
    assert ".ark-output" not in listed.text
    assert "aux.js" not in listed.text
    assert "2" in listed.text and "skipped" in listed.text.lower()

    searched = tools["search"].call({"pattern": "hello"})
    assert searched.ok is True
    assert "src/good.py:1:" in searched.text
    assert ".ark-output" not in searched.text
    assert "aux.js" not in searched.text
    assert "2" in searched.text and "skipped" in searched.text.lower()


def test_read_file_too_long_does_not_save_a_copy_and_tells_to_page() -> None:
    big = ("\n".join(f"line-{i}" for i in range(MAX_OUTPUT_LINES + 40)) + "\n").encode("utf-8")
    ctx, _ = _make_ctx({"src/big.py": big})
    tools = {t.name: t for t in build_working_tools(ctx)}

    res = tools["read_file"].call({"path": "src/big.py"})
    assert res.ok is True
    assert "start_line" in res.text
    assert "max_lines" in res.text
    assert ".ark-output/" not in res.text
    # Ensure no .ark-output file was written to the sandbox.
    assert not any(k.startswith(".ark-output/") for k in ctx.sandbox._files)  # type: ignore[attr-defined]


def test_tools_and_snapshot_work_on_6000_file_workspace() -> None:
    from ark.agent.prompt import build_snapshot

    files = {f"node_modules/pkg/f{i}.js": f"// file {i}\n".encode() for i in range(6000)}
    files["src/app.py"] = b"NEEDLE = 42\n"
    ctx, _ = _make_ctx(files)
    tools = {t.name: t for t in build_working_tools(ctx)}

    # list_files must succeed without hitting ExportLimits.max_files (5000).
    listed = tools["list_files"].call({"prefix": "src"})
    assert listed.ok is True
    assert "src/app.py" in listed.text

    # search must succeed inside the sandbox.
    searched = tools["search"].call({"pattern": "NEEDLE"})
    assert searched.ok is True
    assert "src/app.py:1:" in searched.text

    # write_file case-collision check must succeed on 6000 files.
    w_ok = tools["write_file"].call({"path": "src/new.py", "content": "ok\n"})
    assert w_ok.ok is True
    w_bad = tools["write_file"].call({"path": "src/APP.py", "content": "no\n"})
    assert w_bad.ok is False
    assert "case" in w_bad.text.lower()

    # build_snapshot must succeed without exporting all 6000 files, prune node_modules,
    # stay under the cap, and include src/ files with their byte sizes.
    snap = build_snapshot(ctx.sandbox)
    rendered = snap.render()
    assert "src/app.py" in rendered
    assert "12B" in rendered
    assert "node_modules/" not in rendered
    assert len(rendered.encode("utf-8")) <= 20 * 1024


def test_export_succeeds_after_trimmed_search_output() -> None:
    from ark.app.export_validator import validate_export
    from ark.domain.values import ExportLimits

    lines = "\n".join(f"needle line {i}" for i in range(250)) + "\n"
    ctx, _ = _make_ctx({"src/app.py": lines.encode("utf-8")})
    tools = {t.name: t for t in build_working_tools(ctx)}

    searched = tools["search"].call({"pattern": "needle"})
    assert searched.ok is True
    assert ".ark-output/" in searched.text

    archive = ctx.sandbox.get(("**",), ExportLimits())
    tree = validate_export(archive)
    assert "src/app.py" in tree.files
    assert not any(k.startswith(".ark-output") for k in tree.files)


def test_tools_catch_domain_error_and_return_tool_result() -> None:
    from ark.domain.errors import ExportRefused

    class _RefusingSandbox:
        def put(self, archive: bytes) -> None:
            raise ExportRefused("put refused")

        def exec(self, cmd: object) -> object:
            raise ExportRefused("exec refused")

        def get(self, include: object, limits: object) -> UntrustedArchive:
            raise ExportRefused("export refused")

        def set_network(self, policy: object) -> None:
            return None

        def destroy(self) -> None:
            return None

    ctx = ToolContext(sandbox=_RefusingSandbox(), signals=SessionSignals())  # type: ignore[arg-type]
    tools = {t.name: t for t in build_working_tools(ctx)}
    assert tools["list_files"].call({}).ok is False
    assert tools["search"].call({"pattern": "x"}).ok is False
    assert tools["read_file"].call({"path": "a.py"}).ok is False
    assert tools["write_file"].call({"path": "a.py", "content": "x"}).ok is False
    assert tools["edit_file"].call({"path": "a.py", "target": "a", "replacement": "b"}).ok is False
    assert tools["run"].call({"argv": ["true"]}).ok is False


def test_run_clamps_timeout_to_max_run_timeout() -> None:
    seen_timeouts: list[int] = []

    class _RecordingSandbox:
        def put(self, archive: bytes) -> None:
            return None

        def exec(self, cmd: object) -> object:
            from ark.domain.values import Exited

            seen_timeouts.append(cmd.timeout_s)  # type: ignore[attr-defined]
            return Exited(0, "ok\n", "")

        def get(self, include: object, limits: object) -> UntrustedArchive:
            return UntrustedArchive(b"")

        def set_network(self, policy: object) -> None:
            return None

        def destroy(self) -> None:
            return None

    ctx = ToolContext(sandbox=_RecordingSandbox(), signals=SessionSignals())  # type: ignore[arg-type]
    tools = {t.name: t for t in build_working_tools(ctx)}
    res = tools["run"].call({"argv": ["true"], "timeout_s": MAX_RUN_TIMEOUT_S * 10})
    assert res.ok is True
    assert seen_timeouts == [MAX_RUN_TIMEOUT_S]
    assert MAX_RUN_TIMEOUT_S == 600


def test_list_files_excludes_pruned_directory_names() -> None:
    ctx, _ = _make_ctx(
        {
            "src/app.py": b"ok = True\n",
            "node_modules/pkg/index.js": b"module.exports = {}\n",
            "build/out.txt": b"artifact\n",
        }
    )
    tools = {t.name: t for t in build_working_tools(ctx)}
    listed = tools["list_files"].call({})
    assert listed.ok is True
    assert listed.text == "src/app.py"

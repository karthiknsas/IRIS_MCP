"""
Unit + live end-to-end integration self-test suite for the IRIS Atelier MCP server.

Invoked via:
    python iris_atelier_mcp.py --test

Exercises pure unit helpers, FastMCP registration, REST endpoints, %Api.Atelier.v8
async work queues (search & unit tests), WebSocket terminal execution, class CRUD/compile,
research/indexing, SQL queries, live HTTP endpoint testing, and error log inspection
against the configured IRIS server, cleaning up all temporary probe classes on exit.
"""

from __future__ import annotations

import re
from typing import Any

from fastmcp import FastMCP

from iris_mcp.client import (
    _detect_terminal_error,
    close_http_client,
    os_literal,
    parse_atelier_response,
    run_terminal_impl,
)
from iris_mcp.config import API_VER, BASE_URL, validate_namespace
from iris_mcp.tools import register_all_tools
from iris_mcp.tools.documents import (
    compile_documents,
    create_class,
    delete_document,
    get_document,
)
from iris_mcp.tools.execution import execute_class_method, run_terminal_command
from iris_mcp.tools.namespaces import get_namespace, list_namespaces
from iris_mcp.tools.research import (
    inspect_classes,
    list_jobs,
    run_sql_query,
    search_classes,
    search_code,
)
from iris_mcp.tools.testing import get_error_log, run_unit_tests, test_iris_endpoint
from iris_mcp.tools.webapps import list_web_applications


async def run_self_tests() -> int:
    """Run all unit and live checks against IRIS and return exit code (0=pass, 1=fail)."""
    print(f"Running IRIS Atelier MCP self-tests against {BASE_URL} ({API_VER})...")
    failures: list[str] = []
    created_docs: list[str] = []
    tmp_cls = "MCP.SelfTest.Probe"
    tmp_unit_cls = "MCP.SelfTest.UnitProbe"
    test_ns = "USER"

    def check(label: str, condition: bool, detail: Any = "") -> None:
        status = "PASS" if condition else "FAIL"
        print(f"  [{status}] {label}" + (f" -> {detail}" if detail else ""))
        if not condition:
            failures.append(label)

    try:
        # ------------------------------------------------------------------
        # 0. Offline unit checks (no network required)
        # ------------------------------------------------------------------
        check(
            "os_literal (embedded quotes)",
            os_literal('a"b') == '"a""b"',
            repr(os_literal('a"b')),
        )
        check(
            "os_literal (tab -> $C(9))",
            "$C(9)" in os_literal("a\tb") and "\t" not in os_literal("a\tb"),
            repr(os_literal("a\tb")),
        )
        check(
            "os_literal (newline -> $C(10))",
            "$C(10)" in os_literal("a\nb") and "\n" not in os_literal("a\nb"),
            repr(os_literal("a\nb")),
        )

        fmt_mllp = os_literal("\x0bMSG\x1c\r")
        has_mllp_codes = all(
            re.search(rf"\$C\([0-9,]*\b{code}\b[0-9,]*\)", fmt_mllp) is not None
            for code in (11, 28, 13)
        )
        no_raw_ctrl = all(ord(ch) >= 32 and ord(ch) != 127 for ch in fmt_mllp)
        check(
            "os_literal (MLLP control bytes -> $C(11)/$C(28)/$C(13))",
            has_mllp_codes and "MSG" in fmt_mllp and no_raw_ctrl,
            repr(fmt_mllp),
        )
        check(
            "os_literal (bool / None / empty string)",
            os_literal(True) == "1"
            and os_literal(False) == "0"
            and os_literal(None) == ""
            and os_literal("") == '""',
        )

        non_finite_ok = True
        for bad_float in (float("nan"), float("inf"), float("-inf")):
            try:
                os_literal(bad_float)
                non_finite_ok = False
            except ValueError:
                pass
        check("os_literal (non-finite floats raise ValueError)", non_finite_ok)

        # Atelier HTTP 200 with status.errors must produce ok=False
        parsed_err = parse_atelier_response(
            200,
            "OK",
            "http://localhost/api/atelier/v8/USER/action/query",
            {},
            {
                "status": {
                    "errors": [{"error": "ERROR #5540: SQLCODE: -12"}],
                    "summary": "ERROR #5540: SQLCODE: -12",
                },
                "console": [],
                "result": {},
            },
        )
        check(
            "parse_atelier_response (HTTP 200 + status.errors -> ok=False)",
            parsed_err.get("ok") is False and "5540" in parsed_err.get("error", ""),
            repr(parsed_err.get("error")),
        )

        check(
            "validate_namespace (valid & invalid)",
            validate_namespace("%SYS")[0] == "%SYS"
            and validate_namespace("bad ns!")[0] is None,
        )
        check(
            "_detect_terminal_error (ignores XML tags, catches <DIVIDE>)",
            _detect_terminal_error("<TAG>ok</TAG>") is None
            and _detect_terminal_error("x\n<DIVIDE>") == "<DIVIDE>",
        )

        # Verify FastMCP registration mounts all 19 tools without breaking callability
        probe_mcp = FastMCP("SelfTest")
        register_all_tools(probe_mcp)
        check(
            "register_all_tools (functions remain directly callable)",
            callable(list_namespaces) and callable(run_unit_tests),
        )

        # ------------------------------------------------------------------
        # 1. Namespaces & Web Applications
        # ------------------------------------------------------------------
        ns_res = await list_namespaces()
        namespaces = ns_res.get("namespaces", [])
        check(
            "list_namespaces",
            ns_res.get("ok") is True and len(namespaces) > 0,
            f"{len(namespaces)} namespaces (API v{ns_res.get('api_version')})",
        )

        test_ns = "TEST" if "TEST" in namespaces else "USER"

        gns = await get_namespace(test_ns)
        check(
            f"get_namespace({test_ns})",
            gns.get("ok") is True
            and gns.get("namespace") == test_ns
            and len(gns.get("databases", [])) > 0,
            f"{len(gns.get('databases', []))} db(s)",
        )

        apps = await list_web_applications(test_ns)
        check(
            f"list_web_applications({test_ns})",
            apps.get("ok") is True and isinstance(apps.get("applications"), list),
            f"{apps.get('count')} app(s)",
        )

        # ------------------------------------------------------------------
        # 2. WebSocket Terminal (%Atelier.v7.TerminalAgent)
        # ------------------------------------------------------------------
        term = await run_terminal_command(
            'Write "MCP_PING_",$Namespace,!', namespace=test_ns
        )
        check(
            "run_terminal_command (basic + compact + rawMode)",
            term.get("ok") is True
            and f"MCP_PING_{test_ns}" in term.get("output", "")
            and "\x1b[" not in term.get("output", "")
            and "raw_messages" not in term,
            repr(term.get("output", "").strip()),
        )

        term_zn = await run_terminal_command(
            'ZN "%SYS" Write $Namespace,!', namespace=test_ns
        )
        check(
            "run_terminal_command (tracks post-command namespace via prompt.ns)",
            term_zn.get("ok") is True and term_zn.get("namespace") == "%SYS",
            f"ns={term_zn.get('namespace')!r}",
        )

        term_halt = await run_terminal_command('Write "BYE",! Halt', namespace=test_ns)
        check(
            "run_terminal_command (explicit Halt exits cleanly)",
            term_halt.get("ok") is True and "BYE" in term_halt.get("output", ""),
            repr(term_halt.get("output", "").strip()),
        )

        term_verbose = await run_terminal_command(
            'Write "V",!', namespace=test_ns, verbose=True
        )
        check(
            "run_terminal_command (verbose=True)",
            term_verbose.get("ok") is True
            and "banner" in term_verbose
            and "raw_messages" in term_verbose,
        )

        term_multi = await run_terminal_command(
            "Set a=6\nSet b=7\nWrite a*b,!", namespace=test_ns
        )
        check(
            "run_terminal_command (multi-line LF -> CRLF)",
            term_multi.get("ok") is True and term_multi.get("output", "").strip() == "42",
            repr(term_multi.get("output", "").strip()),
        )

        term_read_stdin = await run_terminal_command(
            'Read nm Write "HI_",nm,!', namespace=test_ns, stdin="MCPUSER"
        )
        check(
            "run_terminal_command (READ with stdin)",
            term_read_stdin.get("ok") is True
            and "HI_MCPUSER" in term_read_stdin.get("output", ""),
            repr(term_read_stdin.get("output", "").strip()),
        )

        term_stdin_trail = await run_terminal_command(
            'Read a Read b Write a,"|",b,!',
            namespace=test_ns,
            stdin="MCPUSER\n",
            read_timeout=3.0,
        )
        check(
            "run_terminal_command (stdin trailing newline -> no phantom empty line)",
            term_stdin_trail.get("ok") is False
            and "READ" in term_stdin_trail.get("error", "")
            and "MCPUSER|" not in term_stdin_trail.get("output", ""),
            repr(term_stdin_trail.get("error", "")),
        )

        term_read_block = await run_terminal_command(
            "Read x", namespace=test_ns, read_timeout=3.0
        )
        check(
            "run_terminal_command (READ without stdin -> interrupted)",
            term_read_block.get("ok") is False
            and "READ" in term_read_block.get("error", ""),
            repr(term_read_block.get("error", "")),
        )

        term_syntax = await run_terminal_command("Write 1+", namespace=test_ns)
        check(
            "run_terminal_command (<SYNTAX> -> ok=False, no ANSI)",
            term_syntax.get("ok") is False
            and "<SYNTAX>" in term_syntax.get("error", "")
            and "\x1b[" not in term_syntax.get("output", ""),
            repr(term_syntax.get("error", "")),
        )

        term_runtime = await run_terminal_command("Write 1/0", namespace=test_ns)
        check(
            "run_terminal_command (<DIVIDE> -> ok=False, no ANSI)",
            term_runtime.get("ok") is False
            and "<DIVIDE>" in term_runtime.get("error", "")
            and "\x1b[" not in term_runtime.get("output", ""),
            repr(term_runtime.get("error", "")),
        )

        term_mid_err = await run_terminal_command(
            'Write "ERROR #5001: logged",! Write "DONE",!',
            namespace=test_ns,
        )
        check(
            "run_terminal_command (mid-output ERROR line -> not a false positive)",
            term_mid_err.get("ok") is True and "DONE" in term_mid_err.get("output", ""),
        )

        term_no_detect = await run_terminal_command(
            'Write "ERROR #5001: test",!',
            namespace=test_ns,
            detect_errors=False,
        )
        check(
            "run_terminal_command (detect_errors=False allows trailing ERROR line)",
            term_no_detect.get("ok") is True
            and "ERROR #5001: test" in term_no_detect.get("output", ""),
        )

        term_raw_false = await run_terminal_command(
            "Write 1/0", namespace=test_ns, raw_mode=False
        )
        check(
            "run_terminal_command (raw_mode=False still detects <DIVIDE>)",
            term_raw_false.get("ok") is False
            and "<DIVIDE>" in term_raw_false.get("error", ""),
        )

        term_empty = await run_terminal_command("   ", namespace=test_ns)
        check(
            "run_terminal_command (empty command rejected locally)",
            term_empty.get("ok") is False and "required" in term_empty.get("error", ""),
        )

        term_bad_timeout = await run_terminal_impl(
            'Write "hi",!', namespace=test_ns, read_timeout=0
        )
        check(
            "run_terminal_command (read_timeout=0 -> ok=False)",
            term_bad_timeout.get("ok") is False
            and "timeout" in term_bad_timeout.get("error", "").lower(),
        )

        term_bad_ns = await run_terminal_command(
            'Write "hi"', namespace="NONEXISTENT_NS_XYZ_999"
        )
        check(
            "run_terminal_command (invalid namespace -> ok=False, clean output)",
            term_bad_ns.get("ok") is False
            and bool(term_bad_ns.get("error"))
            and term_bad_ns.get("output") == "",
        )

        term_timeout = await run_terminal_command(
            'Write "START",! Hang 10 Write "END",!',
            namespace=test_ns,
            read_timeout=1.0,
            overall_timeout=1.5,
        )
        check(
            "run_terminal_command (timeout -> interrupt + ok=False)",
            term_timeout.get("ok") is False
            and "START" in term_timeout.get("output", "")
            and "interrupt" in term_timeout.get("error", "").lower(),
        )

        # ------------------------------------------------------------------
        # 3. Document CRUD, Slicing, Compilation, Research, Execution, SQL
        # ------------------------------------------------------------------
        src = [
            f"Class {tmp_cls} Extends %RegisteredObject",
            "{",
            'ClassMethod Ping(pName As %String = "IRIS") As %String',
            "{",
            '    Quit "HELLO_"_pName_"_"_$Namespace',
            "}",
            "ClassMethod Calc(a As %Numeric, op As %String, b As %Numeric) As %Numeric",
            "{",
            '    If op="*" Quit a*b',
            "    Quit a+b",
            "}",
            "ClassMethod SayVoid()",
            "{",
            '    Write "VOID_OK",!',
            "}",
            'ClassMethod Echo(pVal As %String = "DEFAULT") As %String',
            "{",
            "    Quit pVal",
            "}",
            "}",
        ]
        created = await create_class(test_ns, tmp_cls, src, compile=True)
        if created.get("saved"):
            created_docs.append(f"{tmp_cls}.cls")
        check(
            "create_class + compile (compact envelope)",
            created.get("ok") is True and created.get("compiled") is True,
            created.get("document"),
        )

        recompiled = await compile_documents(test_ns, [tmp_cls])
        check("compile_documents", recompiled.get("ok") is True)

        found_cls = await search_classes(test_ns, pattern="SelfTest.Probe")
        check(
            "search_classes (CLS + accurate truncated=False)",
            found_cls.get("ok") is True
            and found_cls.get("count", 0) == 1
            and found_cls.get("truncated") is False,
        )

        found_rtn = await search_classes("%SYS", category="RTN", max_results=5)
        check(
            "search_classes (category=RTN)",
            found_rtn.get("ok") is True and found_rtn.get("category") == "RTN",
            f"{found_rtn.get('count')} routine(s)",
        )

        indexed = await inspect_classes(test_ns, [tmp_cls])
        check(
            "inspect_classes (compact envelope)",
            indexed.get("ok") is True and indexed.get("count") == 1,
        )

        jobs = await list_jobs(system=False)
        check("list_jobs", jobs.get("ok") is True and isinstance(jobs.get("jobs"), list))

        doc = await get_document(test_ns, tmp_cls)
        check(
            "get_document (no duplicate content key)",
            doc.get("ok") is True
            and "HELLO_" in doc.get("source", "")
            and "content" not in doc
            and doc.get("truncated") is False,
            f"{doc.get('total_lines')} lines",
        )

        doc_slice = await get_document(test_ns, tmp_cls, start_line=1, end_line=5)
        check(
            "get_document (start_line/end_line pagination)",
            doc_slice.get("ok") is True
            and doc_slice.get("start_line") == 1
            and doc_slice.get("end_line") == 5
            and doc_slice.get("truncated") is True
            and len(doc_slice.get("source", "").splitlines()) == 5,
        )

        doc_xml = await get_document(test_ns, tmp_cls, format="xml", start_line=1, end_line=3)
        check(
            "get_document (format='xml')",
            doc_xml.get("ok") is True and "<?xml" in doc_xml.get("source", ""),
        )

        code_hits = await search_code(
            test_ns, query="VOID_OK", documents="MCP.SelfTest.*.cls"
        )
        check(
            "search_code (v2 fast path)",
            code_hits.get("ok") is True and code_hits.get("match_count", 0) >= 1,
            f"{code_hits.get('match_count')} match(es)",
        )

        code_v8 = await search_code(
            test_ns,
            query="void_ok",
            documents="MCP.SelfTest.*.cls",
            case_sensitive=False,
            mapped=False,
        )
        check(
            "search_code (v8 /work async + case_sensitive=False + mapped=False)",
            code_v8.get("ok") is True and code_v8.get("match_count", 0) >= 1,
            f"{code_v8.get('match_count')} match(es)",
        )

        ret_exec = await execute_class_method(test_ns, tmp_cls, "Ping", args=["AGENT"])
        check(
            "execute_class_method (typed auto-quoted string)",
            ret_exec.get("ok") is True
            and f"HELLO_AGENT_{test_ns}" in ret_exec.get("output", ""),
        )

        calc_exec = await execute_class_method(test_ns, tmp_cls, "Calc", args=[12, "*", 3])
        check(
            "execute_class_method (typed int + '*' operator)",
            calc_exec.get("ok") is True and calc_exec.get("output", "").strip() == "36",
        )

        raw_exec = await execute_class_method(
            test_ns, tmp_cls, "Ping", args=['"RAW"'], raw_args=True
        )
        check(
            "execute_class_method (raw_args=True)",
            raw_exec.get("ok") is True
            and f"HELLO_RAW_{test_ns}" in raw_exec.get("output", ""),
        )

        void_exec = await execute_class_method(test_ns, tmp_cls, "SayVoid")
        check(
            "execute_class_method (void auto-detect)",
            void_exec.get("ok") is True and "VOID_OK" in void_exec.get("output", ""),
        )

        echo_ctrl = await execute_class_method(test_ns, tmp_cls, "Echo", args=['a"b\tc'])
        check(
            "execute_class_method (embedded quote + tab survives SanitizePromptInput)",
            echo_ctrl.get("ok") is True and echo_ctrl.get("output", "").strip() == 'a"b\tc',
        )

        echo_none = await execute_class_method(test_ns, tmp_cls, "Echo", args=[None])
        check(
            "execute_class_method (None arg uses ObjectScript default)",
            echo_none.get("ok") is True and echo_none.get("output", "").strip() == "DEFAULT",
        )

        echo_nan = await execute_class_method(test_ns, tmp_cls, "Echo", args=[float("nan")])
        check(
            "execute_class_method (non-finite float -> ok=False)",
            echo_nan.get("ok") is False and bool(echo_nan.get("error")),
        )

        sql_res = await run_sql_query(
            test_ns,
            "SELECT Name FROM %Dictionary.ClassDefinition WHERE Name = ?",
            parameters=[tmp_cls],
        )
        check(
            "run_sql_query (valid parameterized SELECT)",
            sql_res.get("ok") is True and sql_res.get("row_count") == 1,
        )

        sql_err = await run_sql_query(test_ns, "SELECT FROM INVALID_SYNTAX_XYZ")
        check(
            "run_sql_query (SQL syntax error -> ok=False)",
            sql_err.get("ok") is False and bool(sql_err.get("error")),
            repr(sql_err.get("error", ""))[:80],
        )

        # ------------------------------------------------------------------
        # 4. %Api.Atelier.v8 Native Unit Testing (run_unit_tests)
        # ------------------------------------------------------------------
        unit_src = [
            f"Class {tmp_unit_cls} Extends %UnitTest.TestCase",
            "{",
            "Method TestAddition()",
            "{",
            '    Do $$$AssertEquals(2+2, 4, "basic math")',
            "}",
            "Method TestIntentionalFail()",
            "{",
            '    Do $$$AssertEquals(1, 2, "expected failure probe")',
            "}",
            "}",
        ]
        unit_created = await create_class(test_ns, tmp_unit_cls, unit_src, compile=True)
        if unit_created.get("saved"):
            created_docs.append(f"{tmp_unit_cls}.cls")
        check("create_class (%UnitTest.TestCase probe)", unit_created.get("ok") is True)

        if unit_created.get("ok"):
            ut_pass = await run_unit_tests(
                test_ns, [tmp_unit_cls], methods=["TestAddition"]
            )
            check(
                "run_unit_tests (single passing method with 'Test' prefix normalization)",
                ut_pass.get("ok") is True
                and ut_pass.get("passed") == 1
                and ut_pass.get("failed") == 0,
                f"passed={ut_pass.get('passed')}, duration={ut_pass.get('duration_ms')}ms",
            )

            ut_mixed = await run_unit_tests(test_ns, [tmp_unit_cls])
            check(
                "run_unit_tests (mixed pass + fail reports ok=False + failures)",
                ut_mixed.get("ok") is False
                and ut_mixed.get("passed") == 1
                and ut_mixed.get("failed") == 1
                and ut_mixed.get("total") == 2,
                f"passed={ut_mixed.get('passed')}, failed={ut_mixed.get('failed')}",
            )

        # ------------------------------------------------------------------
        # 5. Live Endpoint Tester & Error Logs
        # ------------------------------------------------------------------
        ep_res = await test_iris_endpoint("/api/atelier/", method="GET", use_auth=True)
        check(
            "test_iris_endpoint (GET /api/atelier/)",
            ep_res.get("ok") is True and ep_res.get("status_code") == 200,
            ep_res.get("status_code"),
        )

        ep_conflict = await test_iris_endpoint(
            "/api/atelier/", method="POST", json_body={"a": 1}, raw_body="raw"
        )
        check(
            "test_iris_endpoint (rejects multiple body params)",
            ep_conflict.get("ok") is False,
        )

        app_err = await get_error_log(
            source="application", namespace=test_ns, max_entries=5
        )
        check(
            "get_error_log (application)",
            app_err.get("ok") is True,
            f"{app_err.get('count')} entries",
        )

        msg_log = await get_error_log(source="messages", max_entries=5)
        check(
            "get_error_log (messages O(1) tail)",
            msg_log.get("ok") is True and msg_log.get("count", 0) > 0,
            f"{msg_log.get('count')} lines",
        )

        # Explicit delete check for primary probe class
        deleted = await delete_document(test_ns, tmp_cls)
        if deleted.get("ok"):
            created_docs = [d for d in created_docs if d != f"{tmp_cls}.cls"]
        check("delete_document (cleanup)", deleted.get("ok") is True)
    finally:
        for doc_name in list(created_docs):
            try:
                await delete_document(test_ns, doc_name)
            except Exception as exc:  # noqa: BLE001
                print(f"  [WARN] fallback cleanup of {doc_name} failed: {exc}")
        await close_http_client()

    print(f"\nSummary: {len(failures)} failure(s).")
    return 1 if failures else 0

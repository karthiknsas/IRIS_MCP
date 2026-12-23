"""
Live end-to-end integration self-test suite for the IRIS Atelier MCP server.

Invoked via:
    python iris_atelier_mcp.py --test

Exercises REST endpoints, WebSocket terminal execution, class CRUD/compile,
research/indexing, SQL queries, live HTTP endpoint testing, and error log
inspection against the configured IRIS server, cleaning up its temporary probe
class on completion.
"""

from __future__ import annotations

import re
from typing import Any

from iris_mcp.client import close_http_client, os_format_arg, run_terminal_impl
from iris_mcp.config import API_VER, BASE_URL
from iris_mcp.tools.documents import (
    create_class_impl,
    delete_document_impl,
    get_document_impl,
)
from iris_mcp.tools.execution import execute_class_method_impl
from iris_mcp.tools.namespaces import get_namespace_impl, list_namespaces_impl
from iris_mcp.tools.research import (
    inspect_classes_impl,
    list_jobs_impl,
    run_sql_query_impl,
    search_classes_impl,
    search_code_impl,
)
from iris_mcp.tools.testing import get_error_log_impl, test_iris_endpoint_impl
from iris_mcp.tools.webapps import list_web_applications_impl


async def run_self_tests() -> int:
    """Run all live checks against IRIS and return process exit code (0=pass, 1=fail)."""
    print(f"Running IRIS Atelier MCP self-tests against {BASE_URL} ({API_VER})...")
    failures: list[str] = []
    probe_created = False
    probe_deleted = False
    tmp_cls = "MCP.SelfTest.Probe"
    test_ns = "USER"

    def check(label: str, condition: bool, detail: Any = "") -> None:
        status = "PASS" if condition else "FAIL"
        print(f"  [{status}] {label}" + (f" -> {detail}" if detail else ""))
        if not condition:
            failures.append(label)

    try:
        # 0. Unit checks for os_format_arg (no network required)
        fmt_quotes = os_format_arg('a"b')
        check(
            "os_format_arg (embedded quotes)",
            fmt_quotes == '"a""b"',
            repr(fmt_quotes),
        )

        fmt_tab = os_format_arg("a\tb")
        check(
            "os_format_arg (tab -> $C(9))",
            "$C(9)" in fmt_tab and "\t" not in fmt_tab,
            repr(fmt_tab),
        )

        fmt_nl = os_format_arg("a\nb")
        check(
            "os_format_arg (newline -> $C(10))",
            "$C(10)" in fmt_nl and "\n" not in fmt_nl,
            repr(fmt_nl),
        )

        fmt_mllp = os_format_arg("\x0bMSG\x1c\r")
        has_mllp_codes = all(
            re.search(rf"\$C\([0-9,]*\b{code}\b[0-9,]*\)", fmt_mllp) is not None
            for code in (11, 28, 13)
        )
        no_raw_ctrl = all(ord(ch) >= 32 and ord(ch) != 127 for ch in fmt_mllp)
        check(
            "os_format_arg (MLLP control bytes -> $C(11)/$C(28)/$C(13))",
            has_mllp_codes and "MSG" in fmt_mllp and no_raw_ctrl,
            repr(fmt_mllp),
        )

        check(
            "os_format_arg (bool / None / empty string)",
            os_format_arg(True) == "1"
            and os_format_arg(False) == "0"
            and os_format_arg(None) == ""
            and os_format_arg("") == '""',
            f"True={os_format_arg(True)!r}, False={os_format_arg(False)!r}, "
            f"None={os_format_arg(None)!r}, empty={os_format_arg('')!r}",
        )

        non_finite_ok = True
        non_finite_errs: list[str] = []
        for bad_float in (float("nan"), float("inf"), float("-inf")):
            try:
                res = os_format_arg(bad_float)
                non_finite_ok = False
                non_finite_errs.append(f"{bad_float!r}->{res!r}")
            except ValueError:
                pass
            except Exception as exc:  # noqa: BLE001
                non_finite_ok = False
                non_finite_errs.append(f"{bad_float!r} raised {type(exc).__name__}")
        check(
            "os_format_arg (non-finite floats raise ValueError)",
            non_finite_ok,
            ", ".join(non_finite_errs),
        )

        # 1. Namespaces
        ns_res = await list_namespaces_impl()
        namespaces = ns_res.get("namespaces", [])
        check(
            "list_namespaces",
            ns_res.get("ok") is True and len(namespaces) > 0,
            f"{len(namespaces)} namespaces",
        )

        test_ns = "TEST" if "TEST" in namespaces else "USER"

        gns = await get_namespace_impl(test_ns)
        check(
            f"get_namespace({test_ns})",
            "result" in gns,
            gns.get("result", {}).get("content", {}).get("name"),
        )

        # 2. Web applications
        apps = await list_web_applications_impl(test_ns)
        check(f"list_web_applications({test_ns})", "result" in apps)

        # 3. WebSocket terminal (basic, rawMode, compact/verbose, multiline LF, READ, errors, timeout)
        term = await run_terminal_impl('Write "MCP_PING_",$Namespace,!', namespace=test_ns)
        check(
            "run_terminal_command (basic + compact + rawMode)",
            term.get("ok") is True
            and f"MCP_PING_{test_ns}" in term.get("output", "")
            and "\x1b[" not in term.get("output", "")
            and "raw_messages" not in term,
            repr(term.get("output", "").strip()),
        )

        term_verbose = await run_terminal_impl('Write "V",!', namespace=test_ns, verbose=True)
        check(
            "run_terminal_command (verbose=True)",
            term_verbose.get("ok") is True
            and "banner" in term_verbose
            and "raw_messages" in term_verbose,
        )

        term_multi = await run_terminal_impl("Set a=6\nSet b=7\nWrite a*b,!", namespace=test_ns)
        check(
            "run_terminal_command (multi-line LF -> CRLF)",
            term_multi.get("ok") is True and term_multi.get("output", "").strip() == "42",
            repr(term_multi.get("output", "").strip()),
        )

        term_read_stdin = await run_terminal_impl(
            'Read nm Write "HI_",nm,!', namespace=test_ns, stdin="MCPUSER"
        )
        check(
            "run_terminal_command (READ with stdin)",
            term_read_stdin.get("ok") is True and "HI_MCPUSER" in term_read_stdin.get("output", ""),
            repr(term_read_stdin.get("output", "").strip()),
        )

        term_stdin_trail = await run_terminal_impl(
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

        term_read_block = await run_terminal_impl("Read x", namespace=test_ns, read_timeout=3.0)
        check(
            "run_terminal_command (READ without stdin -> interrupted)",
            term_read_block.get("ok") is False
            and "READ" in term_read_block.get("error", ""),
            repr(term_read_block.get("error", "")),
        )

        term_syntax = await run_terminal_impl("Write 1+", namespace=test_ns)
        check(
            "run_terminal_command (<SYNTAX> -> ok=False, no ANSI)",
            term_syntax.get("ok") is False
            and "<SYNTAX>" in term_syntax.get("error", "")
            and "\x1b[" not in term_syntax.get("output", ""),
            repr(term_syntax.get("error", "")),
        )

        term_runtime = await run_terminal_impl("Write 1/0", namespace=test_ns)
        check(
            "run_terminal_command (<DIVIDE> -> ok=False, no ANSI)",
            term_runtime.get("ok") is False
            and "<DIVIDE>" in term_runtime.get("error", "")
            and "\x1b[" not in term_runtime.get("output", ""),
            repr(term_runtime.get("error", "")),
        )

        term_mid_err = await run_terminal_impl(
            'Write "ERROR #5001: logged",! Write "DONE",!',
            namespace=test_ns,
        )
        check(
            "run_terminal_command (mid-output ERROR line -> not a false positive)",
            term_mid_err.get("ok") is True and "DONE" in term_mid_err.get("output", ""),
            repr(term_mid_err.get("output", "").strip()),
        )

        term_no_detect = await run_terminal_impl(
            'Write "ERROR #5001: test",!',
            namespace=test_ns,
            detect_errors=False,
        )
        check(
            "run_terminal_command (detect_errors=False allows trailing ERROR line)",
            term_no_detect.get("ok") is True
            and "ERROR #5001: test" in term_no_detect.get("output", ""),
            repr(term_no_detect.get("output", "").strip()),
        )

        term_raw_false = await run_terminal_impl(
            "Write 1/0",
            namespace=test_ns,
            raw_mode=False,
        )
        check(
            "run_terminal_command (raw_mode=False still detects <DIVIDE>)",
            term_raw_false.get("ok") is False
            and "<DIVIDE>" in term_raw_false.get("error", ""),
            repr(term_raw_false.get("error", "")),
        )

        term_bad_timeout = await run_terminal_impl(
            'Write "hi",!',
            namespace=test_ns,
            read_timeout=0,
        )
        check(
            "run_terminal_command (read_timeout=0 -> ok=False with timeout error)",
            term_bad_timeout.get("ok") is False
            and "timeout" in term_bad_timeout.get("error", "").lower(),
            repr(term_bad_timeout.get("error", "")),
        )

        term_bad_ns = await run_terminal_impl('Write "hi"', namespace="NONEXISTENT_NS_XYZ_999")
        check(
            "run_terminal_command (invalid namespace -> ok=False, clean output)",
            term_bad_ns.get("ok") is False
            and bool(term_bad_ns.get("error"))
            and term_bad_ns.get("output") == "",
            f"error={term_bad_ns.get('error', '')!r}, output={term_bad_ns.get('output')!r}",
        )

        term_timeout = await run_terminal_impl(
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
            repr(term_timeout.get("error", "")),
        )

        # 4. Class CRUD, compilation, research, execution, SQL, and cleanup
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
        created = await create_class_impl(test_ns, tmp_cls, src, compile=True)
        if created.get("ok") is True:
            probe_created = True
        check("create_class + compile", created.get("ok") is True)

        found_cls = await search_classes_impl(test_ns, pattern="SelfTest.Probe")
        check("search_classes", found_cls.get("count", 0) >= 1, found_cls.get("classes"))

        indexed = await inspect_classes_impl(test_ns, [tmp_cls])
        check(
            "inspect_classes",
            "result" in indexed and len(indexed.get("result", {}).get("content", [])) == 1,
        )

        jobs = await list_jobs_impl(system=False)
        check("list_jobs", "result" in jobs)

        doc = await get_document_impl(test_ns, tmp_cls)
        check("get_document", doc.get("ok") is True and "HELLO_" in doc.get("source", ""))

        code_hits = await search_code_impl(test_ns, query="VOID_OK", documents="MCP.SelfTest.*.cls")
        check("search_code", "result" in code_hits)

        ret_exec = await execute_class_method_impl(test_ns, tmp_cls, "Ping", args=["AGENT"])
        check(
            "execute_class_method (typed auto-quoted string)",
            ret_exec.get("ok") is True and f"HELLO_AGENT_{test_ns}" in ret_exec.get("output", ""),
            repr(ret_exec.get("output", "").strip()),
        )

        calc_exec = await execute_class_method_impl(test_ns, tmp_cls, "Calc", args=[12, "*", 3])
        check(
            "execute_class_method (typed int + '*' operator)",
            calc_exec.get("ok") is True and calc_exec.get("output", "").strip() == "36",
            repr(calc_exec.get("output", "").strip()),
        )

        raw_exec = await execute_class_method_impl(
            test_ns, tmp_cls, "Ping", args=['"RAW"'], raw_args=True
        )
        check(
            "execute_class_method (raw_args=True)",
            raw_exec.get("ok") is True and f"HELLO_RAW_{test_ns}" in raw_exec.get("output", ""),
            repr(raw_exec.get("output", "").strip()),
        )

        void_exec = await execute_class_method_impl(test_ns, tmp_cls, "SayVoid")
        check(
            "execute_class_method (void auto-detect)",
            void_exec.get("ok") is True and "VOID_OK" in void_exec.get("output", ""),
            repr(void_exec.get("output", "").strip()),
        )

        echo_ctrl = await execute_class_method_impl(
            test_ns, tmp_cls, "Echo", args=['a"b\tc']
        )
        check(
            "execute_class_method (embedded quote + tab survives SanitizePromptInput)",
            echo_ctrl.get("ok") is True and echo_ctrl.get("output", "").strip() == 'a"b\tc',
            repr(echo_ctrl.get("output", "")),
        )

        echo_none = await execute_class_method_impl(test_ns, tmp_cls, "Echo", args=[None])
        check(
            "execute_class_method (None arg uses ObjectScript default)",
            echo_none.get("ok") is True and echo_none.get("output", "").strip() == "DEFAULT",
            repr(echo_none.get("output", "").strip()),
        )

        echo_nan = await execute_class_method_impl(
            test_ns, tmp_cls, "Echo", args=[float("nan")]
        )
        check(
            "execute_class_method (non-finite float -> ok=False)",
            echo_nan.get("ok") is False and bool(echo_nan.get("error")),
            repr(echo_nan.get("error", "")),
        )

        echo_timeout = await execute_class_method_impl(
            test_ns,
            tmp_cls,
            "Echo",
            args=["TIMED"],
            read_timeout=15.0,
            overall_timeout=30.0,
        )
        check(
            "execute_class_method (custom read_timeout/overall_timeout)",
            echo_timeout.get("ok") is True and echo_timeout.get("output", "").strip() == "TIMED",
            repr(echo_timeout.get("output", "").strip()),
        )

        sql_res = await run_sql_query_impl(
            test_ns,
            "SELECT Name FROM %Dictionary.ClassDefinition WHERE Name = ?",
            parameters=[tmp_cls],
        )
        check("run_sql_query", "result" in sql_res)

        # 5. Endpoint tester & error logs
        ep_res = await test_iris_endpoint_impl("/api/atelier/", method="GET", use_auth=True)
        check(
            "test_iris_endpoint",
            ep_res.get("ok") is True and ep_res.get("status_code") == 200,
            ep_res.get("status_code"),
        )

        app_err = await get_error_log_impl(source="application", namespace=test_ns, max_entries=5)
        check("get_error_log (application)", app_err.get("ok") is True, f"{app_err.get('count')} entries")

        msg_log = await get_error_log_impl(source="messages", max_entries=5)
        check("get_error_log (messages)", msg_log.get("ok") is True, f"{msg_log.get('count')} lines")

        deleted = await delete_document_impl(test_ns, tmp_cls)
        if deleted.get("ok") is not False:
            probe_deleted = True
        check("delete_document (cleanup)", deleted.get("ok") is not False)
    finally:
        if probe_created and not probe_deleted:
            try:
                await delete_document_impl(test_ns, tmp_cls)
            except Exception as exc:  # noqa: BLE001
                print(f"  [WARN] fallback cleanup of {tmp_cls} failed: {exc}")
        await close_http_client()

    print(f"\nSummary: {len(failures)} failure(s).")
    return 1 if failures else 0

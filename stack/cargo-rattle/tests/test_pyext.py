# Copyright 2026 Rattle Foundation contributors
# SPDX-License-Identifier: Apache-2.0

"""Tests for `cargo rattle pyext`: CPython 3.11+ stable ABI (`abi3`) extension generation and linking.

Four layers:
  1. `PyextValidation`: pure checks of signature lowering, reserved Python/C names, two-parameter
     slice ABI, `export_name` extraction, C string escaping, `.pyi` positional-only stubs, and
     no unused `cleanup:` labels.
  2. `PyextCli`: CLI orchestration using stand-in `rattle` and `cc` tools (matching `test_shared.py`
     and `test_contracts.py`), verifying one-file image linking flags (`-Wl,-Bsymbolic -Wl,-z,nodelete`),
     `--emit-only`, `--features` forwarding, stale-file cleanup, symlink refusal, and error handling.
  3. `PyextBuiltAndCalled`: compiles the real generated C code with the system C compiler against a
     two-parameter-slice C stub, imports the `.abi3.so` into Python, and tests every runtime guard live
     (6th-argument slices, integer bounds, wrong types, format/endianness/stride/read-only/alignment/
     overlap buffer checks, `FE_UPWARD` float narrowing, symbol isolation, and leak checks).
  4. `PyextRealCompiler`: end-to-end builds with the real Rattle compiler (debug and `--release`),
     including 6th-argument slices, `adler32`/`gnu_get_libc_release` isolation, two identically named
     crates in one process, `export_name`, and `rattle/examples/python_clamp`. Runs when
     `$RATTLE_COMPILER` names a compiler package and a C compiler + `Python.h` are available.

Run: python3 -B -m unittest discover -s stack/cargo-rattle/tests -p test_pyext.py -v
"""

import array
import ctypes
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import sysconfig
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from test_build import Fake, STD, write
from test_cargo_rattle import SCRIPT, cargo_rattle
from test_contracts import BY_PATH, LINES, listed
from test_libc_image import ForeignBase


def _has_c_toolchain():
    if sys.platform != "linux":
        return False
    cc = cargo_rattle.find_c_compiler()
    if cc is None:
        return False
    for key in ("include", "platinclude"):
        p = sysconfig.get_path(key)
        if p and (Path(p) / "Python.h").is_file():
            return True
    return False


def _py_includes():
    dirs = []
    for key in ("include", "platinclude"):
        p = sysconfig.get_path(key)
        if p and p not in dirs:
            dirs.append(p)
    return dirs


def _fn_row(name, params, result="()", *, extern="C", exported=True, export_name=None,
            no_mangle=True, generics=(), is_async=False, is_unsafe=False, clauses=(),
            clauses_complete=True, from_macro=False, at_file="src/lib.rt", path=None,
            implementation="written"):
    row = {
        "reason": "function",
        "version": 1,
        "name": name,
        "path": path or ("demo::%s" % name),
        "at": {"file": at_file, "line": 1, "column": 1, "end_line": 1, "end_column": 20,
               "byte_start": 0, "byte_end": 20},
        "body": None if from_macro else {
            "file": at_file, "line": 1, "column": 18, "end_line": 1, "end_column": 20,
            "byte_start": 18, "byte_end": 20,
        },
        "header": 'pub extern "C" fn %s' % name,
        "from_macro": from_macro,
        "owner": None,
        "visibility": "pub",
        "exported": exported,
        "test_only": False,
        "async": is_async,
        "unsafe": is_unsafe,
        "const": False,
        "implementation": implementation,
        "extern": extern,
        "marks": [],
        "generics": list(generics),
        "bounds": [],
        "parameters": [
            {"name": None if pname == "_" else pname, "pattern": pname, "mode": "value",
             "type": {"written": pty, "resolved": pty}}
            for pname, pty in params
        ],
        "result": {"written": result, "resolved": result},
        "clauses": list(clauses),
        "contract_from": None,
        "clauses_complete": clauses_complete,
        "antt": {"module": "Rattle.demo.contracts", "name": name},
    }
    if export_name is not None:
        row["export_name"] = export_name
    elif no_mangle:
        row["no_mangle"] = True
    return row


def _run_py_child(pythonpath, code):
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(p) for p in pythonpath])
    return subprocess.run(
        [sys.executable, "-B", "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


class PyextValidation(unittest.TestCase):
    """Pure validation and code-generation invariants (no external tools required)."""

    def test_slice_is_declared_as_two_c_parameters_never_a_struct(self):
        ex = cargo_rattle.pyext_parse_export(
            _fn_row("sum_sixth", [("a", "u64"), ("b", "u64"), ("c", "u64"), ("d", "u64"),
                                  ("e", "u64"), ("xs", "&[u64]")], "u64")
        )
        self.assertEqual([cp["kind"] for cp in ex["c_params"]],
                         ["scalar", "scalar", "scalar", "scalar", "scalar", "slice_ptr", "slice_len"])
        c_src = cargo_rattle.pyext_generate_c("demo", [ex])
        self.assertNotIn("typedef struct", c_src)
        self.assertIn('extern uint64_t rattle_py_sym_0(uint64_t p0, uint64_t p1, uint64_t p2, uint64_t p3, uint64_t p4, const uint64_t *p5_ptr, size_t p6_len) __asm__("sum_sixth");', c_src)

    def test_refuses_raw_pointers_and_scalar_references(self):
        for bad_ty in ("*const f64", "*mut f64", "*const u8", "*mut u8", "&f64", "&mut f64", "&u64", "&mut u64", "&[bool]", "&mut [bool]", "MyStruct"):
            with self.subTest(bad_ty=bad_ty):
                row = _fn_row("bad", [("x", bad_ty)], "()")
                with self.assertRaises(ValueError):
                    cargo_rattle.pyext_parse_export(row)

    def test_refuses_unsupported_return_generic_async_and_non_c_abi(self):
        with self.assertRaises(ValueError):
            cargo_rattle.pyext_parse_export(_fn_row("ret_slice", [], "&[u8]"))
        with self.assertRaises(ValueError):
            cargo_rattle.pyext_parse_export(_fn_row("gen", [("x", "u64")], "u64", generics=["T"]))
        with self.assertRaises(ValueError):
            cargo_rattle.pyext_parse_export(_fn_row("asfn", [("x", "u64")], "u64", is_async=True))
        with self.assertRaises(ValueError):
            cargo_rattle.pyext_parse_export(_fn_row("rustfn", [("x", "u64")], "u64", extern=None))

    def test_refuses_reserved_python_and_c_names(self):
        bad_names = ("lambda", "in", "class", "def", "from", "return", "match", "case", "type",
                     "int", "struct", "static", "void", "default", "sizeof", "bool", "true",
                     "__init__", "__all__", "_ext", "_typing", "NULL", "main",
                     "PyInit_foo", "Py_None", "_PyInternal", "_Upper",
                     "rattle_py_acquire_buffer", "rattle_py_methods", "rattle_py_wrap_0")
        for bad in bad_names:
            with self.subTest(kind="function", name=bad):
                with self.assertRaises(ValueError):
                    cargo_rattle.pyext_parse_export(_fn_row(bad, [("x", "u64")], "u64"))
        for bad in ("lambda", "in", "from", "return", "int", "struct", "__x", "default"):
            with self.subTest(kind="param", name=bad):
                with self.assertRaises(ValueError):
                    cargo_rattle.pyext_parse_export(_fn_row("ok_fn", [(bad, "u64")], "u64"))
        for bad in ("lambda", "in", "int", "struct", "_leading", "__mod", "1bad", "a-b"):
            with self.subTest(kind="module", name=bad):
                with self.assertRaises(ValueError):
                    cargo_rattle._pyext_check_name(bad, "module")
        with self.assertRaises(ValueError):
            cargo_rattle.pyext_generate_init("demo", [cargo_rattle.pyext_parse_export(_fn_row("_demo", [], "u64"))])

    def test_export_name_and_callback_filtering_from_source_span(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "src"
            src_dir.mkdir()
            src_text = (
                '// #[unsafe(export_name = "commented_out")]\n'
                '/* #[unsafe(no_mangle)] */\n'
                '#[unsafe(export_name = "real_sym")]\n'
                'pub extern "C" fn renamed(x: u64) -> u64 { x }\n\n'
                'pub extern "C" fn callback_only(x: u64) -> u64 { x }\n\n'
                '#[unsafe(no_mangle)]\n'
                'pub extern "C" fn direct(x: u64) -> u64 { x }\n'
            )
            raw = src_text.encode("utf-8")
            (src_dir / "lib.rt").write_bytes(raw)  # the places below count these bytes

            # Span for renamed starts at #[unsafe(export_name...)]
            s1 = raw.index(b'#[unsafe(export_name = "real_sym")]')
            b1 = raw.index(b"{ x }", s1)
            row1 = {"name": "renamed", "at": {"file": "src/lib.rt", "byte_start": s1, "byte_end": b1 + 5},
                    "body": {"byte_start": b1}}
            self.assertEqual(cargo_rattle._pyext_c_symbol(row1, root), "real_sym")

            # Span including commented attributes before callback_only must NOT match comments
            s2 = raw.index(b"// #[unsafe")
            b2 = raw.index(b"{ x }", raw.index(b"callback_only"))
            # Construct a span covering only comment + callback_only
            only_comment_cb = (
                '// #[unsafe(no_mangle)]\n'
                '#[doc = "#[unsafe(no_mangle)]"]\n'
                'pub extern "C" fn cb(x: u64) -> u64 { x }\n'
            )
            (src_dir / "cb.rt").write_text(only_comment_cb, encoding="utf-8")
            row_cb = {"name": "cb", "at": {"file": "src/cb.rt", "byte_start": 0, "byte_end": len(only_comment_cb)},
                      "body": {"byte_start": only_comment_cb.index("{")}}
            self.assertIsNone(cargo_rattle._pyext_c_symbol(row_cb, root))

            s3 = raw.index(b"#[unsafe(no_mangle)]", b2)
            b3 = raw.index(b"{ x }", s3)
            row3 = {"name": "direct", "at": {"file": "src/lib.rt", "byte_start": s3, "byte_end": b3 + 5},
                    "body": {"byte_start": b3}}
            self.assertEqual(cargo_rattle._pyext_c_symbol(row3, root), "direct")

    def test_c_string_literal_uses_octal_escapes_without_hex_ambiguity(self):
        # UTF-8 of 'é' is 0xC3 0xA9; followed by hex digit 'a', \x escapes would eat 'a'.
        lit = cargo_rattle._pyext_c_string_literal("éa")
        self.assertEqual(lit, r'"\303\251a"')

    def test_zero_arg_function_emits_no_unused_cleanup_label(self):
        ex = cargo_rattle.pyext_parse_export(_fn_row("version", [], "u64"))
        c_src = cargo_rattle.pyext_generate_c("demo", [ex])
        self.assertNotIn("rattle_py_cleanup:", c_src)
        self.assertNotIn("goto rattle_py_cleanup;", c_src)

    def test_pyi_stub_uses_positional_only_marker(self):
        exports = [
            cargo_rattle.pyext_parse_export(_fn_row("version", [], "u64")),
            cargo_rattle.pyext_parse_export(_fn_row("clamp", [("xs", "&mut [f32]"), ("lo", "f32")], "usize")),
        ]
        pyi = cargo_rattle.pyext_generate_pyi("demo", exports)
        self.assertIn("def version() -> int: ...", pyi)
        self.assertIn("def clamp(xs: _typing.Any, lo: float, /) -> int: ...", pyi)

    def test_refuses_unsafe_fn_requires_clause_and_incomplete_clauses(self):
        with self.assertRaisesRegex(ValueError, "unsafe fn"):
            cargo_rattle.pyext_parse_export(_fn_row("at", [("xs", "&[u64]"), ("i", "usize")], "u64", is_unsafe=True))
        with self.assertRaisesRegex(ValueError, "requires"):
            cargo_rattle.pyext_parse_export(
                _fn_row("put", [("s", "&mut [u64]"), ("i", "usize"), ("v", "u64")], "()",
                        clauses=[{"kind": "requires", "text": "i < length s.now"}])
            )
        with self.assertRaisesRegex(ValueError, "incomplete contract clauses"):
            cargo_rattle.pyext_parse_export(_fn_row("inc", [("x", "u64")], "u64", clauses_complete=False))
        # An `ensures` clause alone without `requires` is allowed.
        ex = cargo_rattle.pyext_parse_export(
            _fn_row("ok_ens", [("x", "u64")], "u64", clauses=[{"kind": "ensures", "text": "result == x"}])
        )
        self.assertEqual(ex["py_name"], "ok_ens")

    def test_refuses_c_posix_libm_gcc_and_cpython_symbols(self):
        for bad in ("isnan", "isinf", "memcpy", "sin", "sinf", "write", "open", "free",
                    "linux", "unix", "PyErr_Clear", "PyObject_GetBuffer", "pthread_create"):
            with self.subTest(symbol=bad):
                with self.assertRaises(ValueError):
                    cargo_rattle.pyext_parse_export(_fn_row("ok", [("x", "u64")], "u64", export_name=bad))
        # Using a safe C export_name with --strip-prefix still permits clean Python names like `sin`.
        ex = cargo_rattle.pyext_parse_export(
            _fn_row("my_sin", [("x", "f64")], "f64", export_name="my_sin"),
            strip_prefix="my_",
        )
        self.assertEqual((ex["c_name"], ex["py_name"]), ("my_sin", "sin"))

    def test_anonymous_underscore_parameters_lower_cleanly(self):
        ex = cargo_rattle.pyext_parse_export(
            _fn_row("anon", [("_", "u64"), ("_", "f64"), ("_arg0", "u64")], "u64")
        )
        self.assertEqual([a["name"] for a in ex["py_args"]], ["_arg1", "_arg2", "_arg0"])
        pyi = cargo_rattle.pyext_generate_pyi("demo", [ex])
        self.assertIn("def anon(_arg1: int, _arg2: float, _arg0: int, /) -> int: ...", pyi)

    def test_raw_string_export_name_and_unparsed_export_name_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_dir = root / "src"
            src_dir.mkdir()
            src_text = (
                '#[unsafe(export_name = r"raw_sym")]\n'
                'pub extern "C" fn f_raw(x: u64) -> u64 { x }\n\n'
                '#[unsafe(export_name = r#"raw_hash_sym"#)]\n'
                'pub extern "C" fn f_hash(x: u64) -> u64 { x }\n\n'
                '#[doc = r#"#[unsafe(export_name = "fake")]"#]\n'
                'pub extern "C" fn f_doc_only(x: u64) -> u64 { x }\n\n'
                '#[doc = r"ends with \\"]\n'
                '#[unsafe(no_mangle)]\n'
                'pub extern "C" fn after_raw_doc(x: u64) -> u64 { x }\n\n'
                '#[unsafe(export_name = "\\x73ym")]\n'
                'pub extern "C" fn f_escaped(x: u64) -> u64 { x }\n'
            )
            raw = src_text.encode("utf-8")
            (src_dir / "lib.rt").write_bytes(raw)  # the places below count these bytes

            def row_for(marker, name):
                s = raw.index(marker)
                b = raw.index(b"{ x }", s)
                return {
                    "name": name,
                    "at": {"file": "src/lib.rt", "byte_start": s, "byte_end": b + 5},
                    "body": {"byte_start": b},
                }

            self.assertEqual(cargo_rattle._pyext_c_symbol_info(row_for(b'#[unsafe(export_name = r"raw_sym")]', "f_raw"), root),
                             ("raw_sym", None))
            self.assertEqual(cargo_rattle._pyext_c_symbol_info(row_for(b'#[unsafe(export_name = r#"raw_hash_sym"#)]', "f_hash"), root),
                             ("raw_hash_sym", None))
            self.assertEqual(cargo_rattle._pyext_c_symbol_info(row_for(b'#[doc = r#"#[unsafe(export_name = "fake")]"#]', "f_doc_only"), root),
                             (None, None))
            self.assertEqual(cargo_rattle._pyext_c_symbol_info(row_for(b'#[doc = r"ends with \\"]', "after_raw_doc"), root),
                             ("after_raw_doc", None))
            sym, note = cargo_rattle._pyext_c_symbol_info(row_for(b'#[unsafe(export_name = "\\x73ym")]', "f_escaped"), root)
            self.assertIsNone(sym)
            self.assertIsNotNone(note)
            self.assertIn("export_name", note)

    def test_scalars_are_converted_before_buffers_in_generated_c(self):
        ex = cargo_rattle.pyext_parse_export(
            _fn_row("scale_after", [("dst", "&mut [u64]"), ("factor", "u64")], "usize")
        )
        c_src = cargo_rattle.pyext_generate_c("demo", [ex])
        idx_scalar = c_src.index("rattle_py_parse_uint(rattle_py_args[1],")
        idx_buf = c_src.index("rattle_py_acquire_buffer(rattle_py_args[0],")
        self.assertLess(idx_scalar, idx_buf)


class _PyextFake(Fake):
    """Stand-in compiler & C compiler for CLI orchestration tests."""

    def __init__(self, lists=None, *, contract_fail=False):
        super().__init__()
        self.lists = lists or {}
        self.contract_fail = contract_fail
        self.cc_status = 0
        self.cc_err = ""

    def __call__(self, command, cwd):
        tool = Path(command[0]).name
        if tool in ("cc", "gcc", "clang"):
            self.calls.append((list(command), Path(cwd)))
            if self.cc_status == 0:
                Path(command[command.index("-o") + 1]).write_bytes(b"fake-image")
            return self.cc_status, "", self.cc_err
        if command[1] == "contract-list":
            self.calls.append((list(command), Path(cwd)))
            if self.contract_fail:
                return 1, "", "error: synthetic contract-list failure\n"
            name = command[command.index("--crate-name") + 1]
            rows = self.lists.get(name, listed(crate=name))
            out = Path(cwd) / command[command.index("--output") + 1]
            out.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
            return 0, "", ""
        if command[1] == "imports":
            self.calls.append((list(command), Path(cwd)))
            Path(command[command.index("--output") + 1]).write_bytes(b"fake-imports")
            return 0, "", ""
        if command[1] == "link":
            self.calls.append((list(command), Path(cwd)))
            out = Path(cwd) / command[command.index("--output") + 1]
            out.write_bytes(b"fake-abi3-so")
            return 0, "", ""
        return super().__call__(command, cwd)

    def tools(self):
        return [Path(c[0]).name if Path(c[0]).name in ("cc", "gcc", "clang") else c[1] for c, _ in self.calls]


class PyextCli(ForeignBase):
    """CLI orchestration tests using stand-in tools (no real Rattle compiler required)."""

    def _make_lib(self, name="tiny", body='#[unsafe(no_mangle)]\npub extern "C" fn inc(x: u64) -> u64 { x + 1 }\n'):
        code, _, err = self.run_in(self.work, "new", name, "--lib")
        self.assertEqual(code, 0, err)
        folder = self.work / name
        write(folder / "src/lib.rt", body)
        return folder

    def _run_pyext(self, folder, fake, *extra, includes=None):
        inc = includes if includes is not None else [str(self.work / "fake_py_inc")]
        with mock.patch.object(cargo_rattle, "run_compiler", fake), \
             mock.patch.object(cargo_rattle, "_pyext_python_includes", return_value=inc), \
             mock.patch.object(sys, "platform", "linux"):
            return self.run_in(folder, "pyext", "--compiler", str(self.compiler), *extra)

    def test_one_file_image_linking_flags_and_layout(self):
        folder = self._make_lib("tiny")
        row = _fn_row("inc", [("x", "u64")], "u64")
        fake = _PyextFake({"tiny": listed(row, crate="tiny")})
        code, _, err = self._run_pyext(folder, fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.tools(), ["contract-list", "interface", "bodies", "object", "imports", "cc", "link"])

        (cc_cmd,) = [c for c, _ in fake.calls if Path(c[0]).name == "cc"]
        self.assertIn("-shared", cc_cmd)
        self.assertIn("-fPIC", cc_cmd)
        self.assertIn("-Wl,-Bsymbolic", cc_cmd)
        self.assertIn("-Wl,-z,nodelete", cc_cmd)
        self.assertIn("-DPy_LIMITED_API=0x030B0000", cc_cmd)
        self.assertFalse(any(a.startswith("-l:") or "rpath" in a for a in cc_cmd), cc_cmd)

        (link_cmd,) = fake.commands("link")
        self.assertEqual(link_cmd[1:3], ["link", "--unproved"])
        self.assertIn("--image", link_cmd)

        pkg_dir = folder / "target/debug/pyext/tiny"
        self.assertEqual(sorted(p.name for p in pkg_dir.iterdir()),
                         ["__init__.py", "__init__.pyi", "_tiny.abi3.so"])
        self.assertFalse((pkg_dir / "libtiny.so").exists())
        self.assertIn("no verdict covers", err)
        self.assertIn("target/debug/pyext/tiny/_tiny.abi3.so", err)
        self.assertNotIn("PROVED", err)

    def test_refuses_non_owned_files_in_package_dir_and_never_deletes_user_files(self):
        folder = self._make_lib("tiny")
        row = _fn_row("inc", [("x", "u64")], "u64")
        fake = _PyextFake({"tiny": listed(row, crate="tiny")})

        # 1. --out-dir . --module src must NOT wipe src/lib.rt (both normal and --emit-only).
        for extra in ((), ("--emit-only",)):
            code, _, err = self._run_pyext(folder, fake, "--out-dir", ".", "--module", "src", *extra)
            self.assertNotEqual(code, 0)
            self.assertIn("not created by `cargo rattle pyext`", err)
            self.assertTrue((folder / "src/lib.rt").is_file())
            self.assertFalse((folder / "_src.c").exists())

        # 2. Running inside package `tiny` with `--out-dir ..` targets `../tiny` (the project itself).
        code, _, err = self._run_pyext(folder, fake, "--out-dir", "..")
        self.assertNotEqual(code, 0)
        self.assertIn("not created by `cargo rattle pyext`", err)
        self.assertTrue((folder / "Rattle.json").is_file())
        self.assertTrue((folder / "src/lib.rt").is_file())
        self.assertFalse((folder.parent / "_tiny.c").exists())

        # 3. Hand-written helper in python/tiny/helpers.py is preserved and refused.
        py_out = folder / "python"
        (py_out / "tiny").mkdir(parents=True)
        helper = py_out / "tiny/helpers.py"
        helper.write_text("def keep(): return 1\n", encoding="utf-8")
        code, _, err = self._run_pyext(folder, fake, "--out-dir", str(py_out), "--emit-only")
        self.assertNotEqual(code, 0)
        self.assertIn("helpers.py", err)
        self.assertEqual(helper.read_text(encoding="utf-8"), "def keep(): return 1\n")

        # 4. Second run over an existing pyext-only package folder updates in place; switching to
        #    --emit-only removes the owned .abi3.so and refreshes __pycache__/__init__.*.pyc.
        code, _, err = self._run_pyext(folder, fake)
        self.assertEqual(code, 0, err)
        pkg_dir = folder / "target/debug/pyext/tiny"
        pycache = pkg_dir / "__pycache__"
        pycache.mkdir()
        (pycache / "__init__.cpython-312.pyc").write_bytes(b"old-pyc")
        code, _, err = self._run_pyext(folder, fake, "--emit-only")
        self.assertEqual(code, 0, err)
        self.assertEqual(sorted(p.name for p in pkg_dir.iterdir()), ["__init__.py", "__init__.pyi"])
        self.assertFalse((pkg_dir / "_tiny.abi3.so").exists())
        self.assertFalse(pycache.exists())

    def test_refuses_handwritten_init_pyi_c_and_unowned_so_with_and_without_emit_only(self):
        folder = self._make_lib("tiny")
        row = _fn_row("inc", [("x", "u64")], "u64")
        fake = _PyextFake({"tiny": listed(row, crate="tiny")})

        # 1. Hand-written python/tiny/__init__.py (the only file there), with and without --emit-only.
        init_out = folder / "hand_init"
        (init_out / "tiny").mkdir(parents=True)
        hand_init = init_out / "tiny/__init__.py"
        hand_init_text = "def hand_written():\n    return 123\n"
        hand_init.write_text(hand_init_text, encoding="utf-8")
        for extra in ((), ("--emit-only",)):
            with self.subTest(file="__init__.py", extra=extra):
                code, _, err = self._run_pyext(folder, fake, "--out-dir", str(init_out), *extra)
                self.assertNotEqual(code, 0)
                self.assertIn("not created by `cargo rattle pyext`", err)
                self.assertIn("__init__.py", err)
                self.assertEqual(hand_init.read_text(encoding="utf-8"), hand_init_text)
                self.assertFalse((init_out / "tiny/__init__.pyi").exists())
                self.assertFalse((init_out / "tiny/_tiny.abi3.so").exists())
                self.assertFalse((init_out / "_tiny.c").exists())

        # 2. Hand-written python/tiny/__init__.pyi (alone, and beside a generated __init__.py),
        #    with and without --emit-only.
        pyi_out = folder / "hand_pyi"
        (pyi_out / "tiny").mkdir(parents=True)
        hand_pyi = pyi_out / "tiny/__init__.pyi"
        hand_pyi_text = "def hand_stub(x: int) -> int: ...\n"
        hand_pyi.write_text(hand_pyi_text, encoding="utf-8")
        for extra in ((), ("--emit-only",)):
            with self.subTest(file="__init__.pyi_alone", extra=extra):
                code, _, err = self._run_pyext(folder, fake, "--out-dir", str(pyi_out), *extra)
                self.assertNotEqual(code, 0)
                self.assertIn("not created by `cargo rattle pyext`", err)
                self.assertIn("__init__.pyi", err)
                self.assertEqual(hand_pyi.read_text(encoding="utf-8"), hand_pyi_text)
                self.assertFalse((pyi_out / "_tiny.c").exists())

        pyi_mix = folder / "hand_pyi_beside_gen_init"
        code, _, err = self._run_pyext(folder, fake, "--out-dir", str(pyi_mix), "--emit-only")
        self.assertEqual(code, 0, err)
        gen_init_before = (pyi_mix / "tiny/__init__.py").read_text(encoding="utf-8")
        (pyi_mix / "tiny/__init__.pyi").write_text(hand_pyi_text, encoding="utf-8")
        for extra in ((), ("--emit-only",)):
            with self.subTest(file="__init__.pyi_beside_gen", extra=extra):
                code, _, err = self._run_pyext(folder, fake, "--out-dir", str(pyi_mix), *extra)
                self.assertNotEqual(code, 0)
                self.assertIn("not created by `cargo rattle pyext`", err)
                self.assertIn("__init__.pyi", err)
                self.assertEqual((pyi_mix / "tiny/__init__.pyi").read_text(encoding="utf-8"), hand_pyi_text)
                self.assertEqual((pyi_mix / "tiny/__init__.py").read_text(encoding="utf-8"), gen_init_before)

        # 3. Hand-written native/_tiny.c, with and without --emit-only.
        c_out = folder / "hand_c"
        c_out.mkdir()
        hand_c = c_out / "_tiny.c"
        hand_c_text = "/* hand-written native C file */\nint keep_me(void) { return 7; }\n"
        hand_c.write_text(hand_c_text, encoding="utf-8")
        for extra in ((), ("--emit-only",)):
            with self.subTest(file="_tiny.c", extra=extra):
                code, _, err = self._run_pyext(folder, fake, "--out-dir", str(c_out), *extra)
                self.assertNotEqual(code, 0)
                self.assertIn("not created by `cargo rattle pyext`", err)
                self.assertIn("_tiny.c", err)
                self.assertEqual(hand_c.read_text(encoding="utf-8"), hand_c_text)
                self.assertFalse((c_out / "tiny").exists())

        # 4. Standalone or unowned _tiny.abi3.so (without a generated __init__.py beside it)
        #    must neither be overwritten nor removed by --emit-only.
        so_out = folder / "hand_so"
        (so_out / "tiny").mkdir(parents=True)
        hand_so = so_out / "tiny/_tiny.abi3.so"
        hand_so_bytes = b"\x7fELF-handwritten-binary-sentinel"
        hand_so.write_bytes(hand_so_bytes)
        for extra in ((), ("--emit-only",)):
            with self.subTest(file="_tiny.abi3.so", extra=extra):
                code, _, err = self._run_pyext(folder, fake, "--out-dir", str(so_out), *extra)
                self.assertNotEqual(code, 0)
                self.assertIn("not created by `cargo rattle pyext`", err)
                self.assertIn("_tiny.abi3.so", err)
                self.assertEqual(hand_so.read_bytes(), hand_so_bytes)

        # 5. Generated header for a different module or raw non-UTF-8 bytes in __init__.py are refused.
        other_out = folder / "wrong_mod_header"
        (other_out / "tiny").mkdir(parents=True)
        wrong_hdr = cargo_rattle.pyext_generate_init("other_mod", [cargo_rattle.pyext_parse_export(row)])
        (other_out / "tiny/__init__.py").write_text(wrong_hdr, encoding="utf-8")
        code, _, err = self._run_pyext(folder, fake, "--out-dir", str(other_out), "--emit-only")
        self.assertNotEqual(code, 0)
        self.assertIn("not created by `cargo rattle pyext`", err)
        self.assertEqual((other_out / "tiny/__init__.py").read_text(encoding="utf-8"), wrong_hdr)

        bin_out = folder / "binary_init"
        (bin_out / "tiny").mkdir(parents=True)
        bin_bytes = b"\x80\x81\x00\xffnot-utf8"
        (bin_out / "tiny/__init__.py").write_bytes(bin_bytes)
        code, _, err = self._run_pyext(folder, fake, "--out-dir", str(bin_out), "--emit-only")
        self.assertNotEqual(code, 0)
        self.assertNotIn("Traceback", err)
        self.assertIn("not created by `cargo rattle pyext`", err)
        self.assertEqual((bin_out / "tiny/__init__.py").read_bytes(), bin_bytes)

        # 6. Genuine pyext-generated outputs can be rebuilt, switched to --emit-only, and rebuilt again.
        clean_out = folder / "clean_roundtrip"
        code, _, err = self._run_pyext(folder, fake, "--out-dir", str(clean_out))
        self.assertEqual(code, 0, err)
        code, _, err = self._run_pyext(folder, fake, "--out-dir", str(clean_out))
        self.assertEqual(code, 0, err)
        code, _, err = self._run_pyext(folder, fake, "--out-dir", str(clean_out), "--emit-only")
        self.assertEqual(code, 0, err)
        self.assertFalse((clean_out / "tiny/_tiny.abi3.so").exists())
        code, _, err = self._run_pyext(folder, fake, "--out-dir", str(clean_out))
        self.assertEqual(code, 0, err)
        self.assertTrue((clean_out / "tiny/_tiny.abi3.so").is_file())

    def test_raw_export_name_and_unparsed_export_name_note_in_cli(self):
        src = (
            '#[unsafe(export_name = r"raw_inc")]\n'
            'pub extern "C" fn f_raw(x: u64) -> u64 { x + 1 }\n\n'
            '#[unsafe(export_name = "\\x65sc")]\n'
            'pub extern "C" fn f_esc(x: u64) -> u64 { x + 2 }\n'
        )
        folder = self._make_lib("tiny", body=src)
        raw_bytes = src.encode("utf-8")

        def make_row(marker, name):
            s = raw_bytes.index(marker)
            b = raw_bytes.index(b"{ x +", s)
            r = _fn_row(name, [("x", "u64")], "u64", no_mangle=False, path="tiny::%s" % name)
            r["at"]["byte_start"] = s
            r["at"]["byte_end"] = raw_bytes.index(b"\n", b)
            r["body"]["byte_start"] = b
            return r

        r_raw = make_row(b'#[unsafe(export_name = r"raw_inc")]', "f_raw")
        r_esc = make_row(b'#[unsafe(export_name = "\\x65sc")]', "f_esc")
        fake = _PyextFake({"tiny": listed(r_raw, r_esc, crate="tiny")})
        code, _, err = self._run_pyext(folder, fake, "--emit-only")
        self.assertEqual(code, 0, err)
        self.assertIn("tiny::f_esc", err)
        self.assertIn("export_name", err)
        init_txt = (folder / "target/debug/pyext/tiny/__init__.py").read_text(encoding="utf-8")
        self.assertIn("raw_inc = _ext.raw_inc", init_txt)
        self.assertNotIn("f_esc", init_txt)

    def test_refuses_symlinks_inside_project_nested_and_at_destination(self):
        folder = self._make_lib("tiny")
        row = _fn_row("inc", [("x", "u64")], "u64")
        fake = _PyextFake({"tiny": listed(row, crate="tiny")})
        outside = self.work / "outside_target"
        (outside / "out/tiny").mkdir(parents=True)
        sentinel = outside / "out/tiny/precious.txt"
        sentinel.write_text("safe", encoding="utf-8")

        # Symlink INSIDE the project followed via relative and absolute --out-dir sub/out
        sub_link = folder / "sub"
        sub_link.symlink_to(outside)
        for out_val in ("sub/out", str(folder / "sub/out"), "sub/../out"):
            with self.subTest(out_dir=out_val):
                code, _, err = self._run_pyext(folder, fake, "--out-dir", out_val)
                self.assertNotEqual(code, 0)
                self.assertIn("symbolic link", err)
                self.assertEqual(sentinel.read_text(encoding="utf-8"), "safe")

        # Symlink outside the project (direct and nested)
        link_out = self.work / "out_link"
        link_out.symlink_to(outside)
        for out_val in (str(link_out), str(link_out / "out")):
            with self.subTest(out_dir=out_val):
                code, _, err = self._run_pyext(folder, fake, "--out-dir", out_val)
                self.assertNotEqual(code, 0)
                self.assertIn("symbolic link", err)
                self.assertEqual(sentinel.read_text(encoding="utf-8"), "safe")

        # Symlink at package dir or generated C file or file inside package dir
        real_out = self.work / "real_out"
        real_out.mkdir()
        (real_out / "tiny").symlink_to(outside)
        code, _, err = self._run_pyext(folder, fake, "--out-dir", str(real_out))
        self.assertNotEqual(code, 0)
        self.assertIn("symbolic link", err)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "safe")

        (real_out / "tiny").unlink()
        (real_out / "tiny").mkdir()
        (real_out / "tiny/__init__.py").symlink_to(sentinel)
        code, _, err = self._run_pyext(folder, fake, "--out-dir", str(real_out))
        self.assertNotEqual(code, 0)
        self.assertIn("symbolic link", err)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "safe")

    def test_out_dir_file_and_relative_out_dir_from_caller_cwd(self):
        folder = self._make_lib("tiny")
        row = _fn_row("inc", [("x", "u64")], "u64")
        fake = _PyextFake({"tiny": listed(row, crate="tiny")})

        # --out-dir pointing to an existing regular file (or under it) exits cleanly, no traceback
        reg = folder / "a_file"
        reg.write_text("not a dir\n", encoding="utf-8")
        for out_val in (str(reg), str(reg / "nested")):
            code, _, err = self._run_pyext(folder, fake, "--out-dir", out_val, "--emit-only")
            self.assertNotEqual(code, 0)
            self.assertNotIn("Traceback", err)
            self.assertIn("not a directory", err)

        # Relative --out-dir is resolved from the caller's cwd, not the package root
        nested = folder / "caller_sub"
        nested.mkdir()
        code, _, err = self._run_pyext(nested, fake, "--out-dir", "rel_out", "--emit-only")
        self.assertEqual(code, 0, err)
        self.assertTrue((nested / "rel_out/tiny/__init__.py").is_file())
        self.assertFalse((folder / "rel_out").exists())

        # Help text documents relative --out-dir resolution
        code, out, err = self.run_in(folder, "pyext", "--help")
        self.assertEqual(code, 0, err)
        self.assertIn("current directory", out)

    def test_subfolder_crate_and_notes_for_macro_and_private_module_exports(self):
        folder = self.work / "subproj"
        (folder / "api/src").mkdir(parents=True)
        write(folder / "Rattle.json", json.dumps({
            "name": "subproj",
            "version": "0.1.0",
            "crates": {"api": {"path": "api"}},
        }))
        lib_src = (
            '#[unsafe(no_mangle)]\n'
            'pub extern "C" fn add_one(x: u64) -> u64 { x + 1 }\n'
        )
        other_src = (
            '#[unsafe(no_mangle)]\n'
            'pub extern "C" fn hidden_mod_fn(x: u64) -> u64 { x + 2 }\n'
        )
        write(folder / "api/src/lib.rt", lib_src)
        write(folder / "api/src/other.rt", other_src)

        r_pub = _fn_row("add_one", [("x", "u64")], "u64", no_mangle=False,
                        at_file="api/src/lib.rt", path="api::add_one")
        r_pub["at"]["byte_start"] = 0
        r_pub["at"]["byte_end"] = len(lib_src)
        r_pub["body"]["byte_start"] = lib_src.index("{")

        r_priv = _fn_row("hidden_mod_fn", [("x", "u64")], "u64", exported=False, no_mangle=False,
                         at_file="api/src/other.rt", path="api::other::hidden_mod_fn")
        r_priv["at"]["byte_start"] = 0
        r_priv["at"]["byte_end"] = len(other_src)
        r_priv["body"]["byte_start"] = other_src.index("{")

        r_macro = _fn_row("from_macro", [("x", "u64")], "u64", exported=True, no_mangle=False,
                          from_macro=True, at_file="api/src/lib.rt", path="api::from_macro")

        fake = _PyextFake({"api": listed(r_pub, r_priv, r_macro, crate="api")})
        code, _, err = self._run_pyext(folder, fake, "--crate", "api", "--emit-only")
        self.assertEqual(code, 0, err)
        self.assertIn("api::from_macro", err)
        self.assertIn("hidden_mod_fn", err)
        init_txt = (folder / "target/debug/pyext/api/__init__.py").read_text(encoding="utf-8")
        self.assertIn("add_one = _ext.add_one", init_txt)

    def test_contract_list_failure_refuses_with_no_regex_fallback(self):
        folder = self._make_lib("tiny")
        fake = _PyextFake(contract_fail=True)
        code, _, err = self._run_pyext(folder, fake)
        self.assertNotEqual(code, 0)
        self.assertEqual(fake.tools(), ["contract-list"])
        self.assertFalse((folder / "target/debug/pyext").exists())

    def test_emit_only_and_non_linux_refusal(self):
        folder = self._make_lib("tiny")
        row = _fn_row("inc", [("x", "u64")], "u64")
        fake = _PyextFake({"tiny": listed(row, crate="tiny")})
        code, _, err = self._run_pyext(folder, fake, "--emit-only")
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.tools(), ["contract-list"])
        pkg_dir = folder / "target/debug/pyext/tiny"
        self.assertEqual(sorted(p.name for p in pkg_dir.iterdir()), ["__init__.py", "__init__.pyi"])
        self.assertTrue((folder / "target/debug/pyext/_tiny.c").is_file())

        with mock.patch.object(cargo_rattle, "run_compiler", fake), \
             mock.patch.object(sys, "platform", "darwin"):
            code, _, err = self.run_in(folder, "pyext")
        self.assertNotEqual(code, 0)
        self.assertIn("Linux ELF", err)

    def test_strip_prefix_duplicate_collision_refused(self):
        folder = self._make_lib("tiny")
        r1 = _fn_row("foo_step", [("x", "u64")], "u64")
        r2 = _fn_row("step", [("x", "u64")], "u64")
        fake = _PyextFake({"tiny": listed(r1, r2, crate="tiny")})
        code, _, err = self._run_pyext(folder, fake, "--emit-only", "--strip-prefix", "foo_")
        self.assertNotEqual(code, 0)
        self.assertIn("duplicate Python function name", err)

    def test_features_forwarded_to_contract_list_and_compiler(self):
        folder = self._make_lib("tiny")
        manifest = json.loads((folder / "Rattle.json").read_text(encoding="utf-8"))
        manifest["features"] = {"fast": []}
        (folder / "Rattle.json").write_text(json.dumps(manifest), encoding="utf-8")
        row = _fn_row("inc", [("x", "u64")], "u64")
        fake = _PyextFake({"tiny": listed(row, crate="tiny")})
        code, _, err = self._run_pyext(folder, fake, "--features", "fast")
        self.assertEqual(code, 0, err)
        (cl_cmd,) = fake.commands("contract-list")
        self.assertIn("--feature", cl_cmd)
        self.assertIn("tiny/fast", cl_cmd)
        (bodies_cmd,) = fake.commands("bodies")
        self.assertIn("tiny/fast", bodies_cmd)

    def test_missing_c_compiler_refused(self):
        folder = self._make_lib("tiny")
        row = _fn_row("inc", [("x", "u64")], "u64")
        fake = _PyextFake({"tiny": listed(row, crate="tiny")})
        (self.bin / "cc").unlink()
        code, _, err = self._run_pyext(folder, fake)
        self.assertNotEqual(code, 0)
        self.assertIn("needs a C compiler", err)


@unittest.skipUnless(_has_c_toolchain(), "needs Linux, C compiler, and Python.h")
class PyextBuiltAndCalled(unittest.TestCase):
    """Builds real CPython abi3 extensions from generated C + C ABI stubs and calls them in Python."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="rattle_pyext_c_test_")
        cls.root = Path(cls.tmp.name)
        cls.cc = str(cargo_rattle.find_c_compiler())
        cls.includes = _py_includes()

        cls.exports = [
            cargo_rattle.pyext_parse_export(_fn_row("version", [], "u64")),
            cargo_rattle.pyext_parse_export(_fn_row("id_bool", [("v", "bool")], "bool")),
            cargo_rattle.pyext_parse_export(_fn_row("id_u8", [("v", "u8")], "u8")),
            cargo_rattle.pyext_parse_export(_fn_row("id_u16", [("v", "u16")], "u16")),
            cargo_rattle.pyext_parse_export(_fn_row("id_u32", [("v", "u32")], "u32")),
            cargo_rattle.pyext_parse_export(_fn_row("id_u64", [("v", "u64")], "u64")),
            cargo_rattle.pyext_parse_export(_fn_row("id_usize", [("v", "usize")], "usize")),
            cargo_rattle.pyext_parse_export(_fn_row("id_i8", [("v", "i8")], "i8")),
            cargo_rattle.pyext_parse_export(_fn_row("id_i16", [("v", "i16")], "i16")),
            cargo_rattle.pyext_parse_export(_fn_row("id_i32", [("v", "i32")], "i32")),
            cargo_rattle.pyext_parse_export(_fn_row("id_i64", [("v", "i64")], "i64")),
            cargo_rattle.pyext_parse_export(_fn_row("id_isize", [("v", "isize")], "isize")),
            cargo_rattle.pyext_parse_export(_fn_row("id_f32", [("v", "f32")], "f32")),
            cargo_rattle.pyext_parse_export(_fn_row("id_f64", [("v", "f64")], "f64")),
            cargo_rattle.pyext_parse_export(
                _fn_row("sum_sixth", [("a", "u64"), ("b", "u64"), ("c", "u64"),
                                      ("d", "u64"), ("e", "u64"), ("xs", "&[u64]")], "u64")
            ),
            cargo_rattle.pyext_parse_export(
                _fn_row("add_sixth_mut", [("a", "u64"), ("b", "u64"), ("c", "u64"),
                                          ("d", "u64"), ("e", "u64"), ("dst", "&mut [u64]")], "()")
            ),
            cargo_rattle.pyext_parse_export(
                _fn_row("copy_u64", [("src", "&[u64]"), ("dst", "&mut [u64]")], "usize")
            ),
            cargo_rattle.pyext_parse_export(
                _fn_row("add_pair_mut", [("a", "&mut [u64]"), ("b", "&mut [u64]")], "usize")
            ),
            cargo_rattle.pyext_parse_export(
                _fn_row("dot_ro", [("a", "&[u64]"), ("b", "&[u64]")], "u64")
            ),
            cargo_rattle.pyext_parse_export(
                _fn_row("sum_bytes", [("xs", "&[u8]")], "u64")
            ),
            cargo_rattle.pyext_parse_export(
                _fn_row("sum_f32", [("xs", "&[f32]")], "f64")
            ),
            cargo_rattle.pyext_parse_export(
                _fn_row("adler32", [("a", "u64"), ("b", "u64"), ("c", "u64")], "u64")
            ),
            cargo_rattle.pyext_parse_export(
                _fn_row("gnu_get_libc_release", [("x", "u64")], "u64")
            ),
            cargo_rattle.pyext_parse_export(
                _fn_row("args", [("x", "u64")], "u64")
            ),
            cargo_rattle.pyext_parse_export(
                _fn_row("self", [("x", "u64")], "u64")
            ),
            cargo_rattle.pyext_parse_export(
                _fn_row("anon_keep_second", [("_", "u64"), ("x", "u64")], "u64")
            ),
            cargo_rattle.pyext_parse_export(
                _fn_row("scale_after", [("dst", "&mut [u64]"), ("factor", "u64")], "usize")
            ),
            cargo_rattle.pyext_parse_export(
                _fn_row("scale_after_f64", [("dst", "&mut [f64]"), ("factor", "f64")], "usize")
            ),
        ]

        stub_c = """
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

uint64_t version(void) { return 42; }
bool id_bool(bool v) { return v; }
uint8_t id_u8(uint8_t v) { return v; }
uint16_t id_u16(uint16_t v) { return v; }
uint32_t id_u32(uint32_t v) { return v; }
uint64_t id_u64(uint64_t v) { return v; }
size_t id_usize(size_t v) { return v; }
int8_t id_i8(int8_t v) { return v; }
int16_t id_i16(int16_t v) { return v; }
int32_t id_i32(int32_t v) { return v; }
int64_t id_i64(int64_t v) { return v; }
ptrdiff_t id_isize(ptrdiff_t v) { return v; }
float id_f32(float v) { return v; }
double id_f64(double v) { return v; }

uint64_t sum_sixth(uint64_t a, uint64_t b, uint64_t c, uint64_t d, uint64_t e,
                   const uint64_t *ptr, size_t len) {
    if (ptr == NULL) return 0xDEADBEEFULL;
    if (((uintptr_t)ptr % 8) != 0) return 0xBAD0A11FULL;
    uint64_t acc = a + b + c + d + e;
    for (size_t i = 0; i < len; ++i) acc += ptr[i];
    return acc;
}

void add_sixth_mut(uint64_t a, uint64_t b, uint64_t c, uint64_t d, uint64_t e,
                   uint64_t *ptr, size_t len) {
    uint64_t delta = a + b + c + d + e;
    for (size_t i = 0; i < len; ++i) ptr[i] += delta;
}

size_t copy_u64(const uint64_t *src, size_t src_len, uint64_t *dst, size_t dst_len) {
    size_t n = src_len < dst_len ? src_len : dst_len;
    for (size_t i = 0; i < n; ++i) dst[i] = src[i];
    return n;
}

size_t add_pair_mut(uint64_t *a, size_t alen, uint64_t *b, size_t blen) {
    size_t n = alen < blen ? alen : blen;
    for (size_t i = 0; i < n; ++i) { a[i] += 1; b[i] += 2; }
    return n;
}

uint64_t dot_ro(const uint64_t *a, size_t alen, const uint64_t *b, size_t blen) {
    size_t n = alen < blen ? alen : blen;
    uint64_t acc = 0;
    for (size_t i = 0; i < n; ++i) acc += a[i] * b[i];
    return acc;
}

uint64_t sum_bytes(const uint8_t *ptr, size_t len) {
    if (ptr == NULL) return 0xDEADBEEFULL;
    uint64_t acc = 0;
    for (size_t i = 0; i < len; ++i) acc += ptr[i];
    return acc;
}

double sum_f32(const float *ptr, size_t len) {
    double acc = 0.0;
    for (size_t i = 0; i < len; ++i) acc += (double)ptr[i];
    return acc;
}

uint64_t adler32(uint64_t a, uint64_t b, uint64_t c) { (void)b; (void)c; return a; }
uint64_t gnu_get_libc_release(uint64_t x) { return x; }
uint64_t args(uint64_t x) { return x + 10; }
uint64_t self(uint64_t x) { return x + 20; }
uint64_t anon_keep_second(uint64_t a, uint64_t x) { (void)a; return x + 3; }
size_t scale_after(uint64_t *ptr, size_t len, uint64_t factor) {
    for (size_t i = 0; i < len; ++i) ptr[i] *= factor;
    return len;
}
size_t scale_after_f64(double *ptr, size_t len, double factor) {
    for (size_t i = 0; i < len; ++i) ptr[i] *= factor;
    return len;
}
"""
        cls._build_pkg("pyext_live", cls.exports, stub_c)

        # Two separate packages exporting identically named `which`
        which_ex = [cargo_rattle.pyext_parse_export(_fn_row("which", [("x", "u64")], "u64"))]
        cls._build_pkg("k_one", which_ex, "#include <stdint.h>\nuint64_t which(uint64_t x) { return x + 1; }\n")
        cls._build_pkg("k_two", which_ex, "#include <stdint.h>\nuint64_t which(uint64_t x) { return x + 2; }\n")

    @classmethod
    def _build_pkg(cls, mod_name, exports, stub_c):
        pkg_dir = cls.root / mod_name
        pkg_dir.mkdir(parents=True, exist_ok=True)
        c_gen = cls.root / ("_%s.c" % mod_name)
        c_stub = cls.root / ("_%s_stub.c" % mod_name)
        c_gen.write_text(cargo_rattle.pyext_generate_c(mod_name, exports), encoding="utf-8")
        c_stub.write_text(stub_c, encoding="utf-8")
        (pkg_dir / "__init__.py").write_text(cargo_rattle.pyext_generate_init(mod_name, exports), encoding="utf-8")
        (pkg_dir / "__init__.pyi").write_text(cargo_rattle.pyext_generate_pyi(mod_name, exports), encoding="utf-8")
        ext_so = pkg_dir / ("_%s.abi3.so" % mod_name)
        cmd = (
            [cls.cc, "-shared", "-fPIC", "-O2", "-Wall", "-Wextra", "-Werror",
             "-DPy_LIMITED_API=%s" % cargo_rattle._PYEXT_ABI_HEX]
            + ["-I%s" % d for d in cls.includes]
            + ["-Wl,-Bsymbolic", "-Wl,-z,nodelete", "-o", str(ext_so), str(c_gen), str(c_stub), "-lc"]
        )
        done = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if done.returncode != 0:
            raise AssertionError("compile failed for %s:\n%s\n%s" % (mod_name, done.stdout, done.stderr))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_sixth_arg_slices_and_empty_sentinel(self):
        done = _run_py_child([self.root], """
import array, pyext_live
assert pyext_live.version() == 42
xs = array.array("Q", [10, 20, 30])
assert pyext_live.sum_sixth(1, 2, 3, 4, 5, xs) == 75
assert pyext_live.sum_sixth(1, 2, 3, 4, 5, array.array("Q", [])) == 15

dst = array.array("Q", [100, 200])
assert pyext_live.add_sixth_mut(1, 2, 3, 4, 5, dst) is None
assert list(dst) == [115, 215]
""")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_scalar_ranges_wrong_types_and_positional_only(self):
        done = _run_py_child([self.root], """
import pyext_live

assert pyext_live.id_bool(True) is True
assert pyext_live.id_bool(False) is False
for bad in (0, 1, "true", None):
    try:
        pyext_live.id_bool(bad)
        raise AssertionError(f"expected TypeError for id_bool({bad!r})")
    except TypeError:
        pass

bounds = [
    ("id_u8", 0, (1 << 8) - 1),
    ("id_u16", 0, (1 << 16) - 1),
    ("id_u32", 0, (1 << 32) - 1),
    ("id_u64", 0, (1 << 64) - 1),
    ("id_usize", 0, (1 << 64) - 1),
    ("id_i8", -(1 << 7), (1 << 7) - 1),
    ("id_i16", -(1 << 15), (1 << 15) - 1),
    ("id_i32", -(1 << 31), (1 << 31) - 1),
    ("id_i64", -(1 << 63), (1 << 63) - 1),
    ("id_isize", -(1 << 63), (1 << 63) - 1),
]
for fn_name, lo, hi in bounds:
    fn = getattr(pyext_live, fn_name)
    assert fn(lo) == lo
    assert fn(hi) == hi
    for oob in (lo - 1, hi + 1, -(1 << 100), 1 << 100):
        try:
            fn(oob)
            raise AssertionError(f"expected OverflowError for {fn_name}({oob})")
        except OverflowError:
            pass
    for bad in (True, False, 1.5, "1", None):
        try:
            fn(bad)
            raise AssertionError(f"expected TypeError for {fn_name}({bad!r})")
        except TypeError:
            pass

for fn_name in ("id_f32", "id_f64"):
    fn = getattr(pyext_live, fn_name)
    for bad in (True, False, "1.0", None):
        try:
            fn(bad)
            raise AssertionError(f"expected TypeError for {fn_name}({bad!r})")
        except TypeError:
            pass

# __index__ integer objects (including NumPy integer scalars when installed)
class CustomIdx:
    def __init__(self, v):
        self.v = v
    def __index__(self):
        return self.v

assert pyext_live.id_u64(CustomIdx((1 << 64) - 1)) == (1 << 64) - 1
assert pyext_live.id_i64(CustomIdx(-(1 << 63))) == -(1 << 63)
assert pyext_live.anon_keep_second(CustomIdx(99), CustomIdx(5)) == 8
assert pyext_live.id_f64(CustomIdx(7)) == 7.0
class MyInt(int):
    pass
assert pyext_live.id_u64(CustomIdx(MyInt(77))) == 77
assert pyext_live.id_i64(CustomIdx(MyInt(-77))) == -77
assert pyext_live.id_f64(CustomIdx(MyInt(77))) == 77.0
for fn_name in ("id_u8", "id_u64", "id_i8", "id_i64", "id_f32", "id_f64"):
    fn = getattr(pyext_live, fn_name)
    for bad_idx in (True, False, "not-int"):
        try:
            fn(CustomIdx(bad_idx))
            raise AssertionError(f"expected TypeError for {fn_name}(CustomIdx({bad_idx!r}))")
        except TypeError:
            pass
class RaisingIdx:
    def __index__(self):
        raise RuntimeError("boom")
for fn_name in ("id_u64", "id_i64", "id_f64"):
    try:
        getattr(pyext_live, fn_name)(RaisingIdx())
        raise AssertionError(f"expected RuntimeError for {fn_name}(RaisingIdx())")
    except RuntimeError as e:
        assert "boom" in str(e)
try:
    pyext_live.id_u64(CustomIdx(-1))
    raise AssertionError("expected OverflowError for negative __index__")
except OverflowError:
    pass
try:
    pyext_live.id_u8(CustomIdx(256))
    raise AssertionError("expected OverflowError for out-of-range __index__")
except OverflowError:
    pass

try:
    import numpy as np
except ImportError:
    np = None
if np is not None:
    assert pyext_live.id_u64(np.uint64((1 << 64) - 1)) == (1 << 64) - 1
    assert pyext_live.id_i64(np.int64(-(1 << 63))) == -(1 << 63)
    assert pyext_live.id_i8(np.int8(-128)) == -128
    assert pyext_live.id_f32(np.float32(0.5)) == 0.5
    try:
        pyext_live.id_u64(np.int64(-1))
        raise AssertionError("expected OverflowError for np.int64(-1) -> u64")
    except OverflowError:
        pass
    try:
        pyext_live.id_u64(np.float32(1.5))
        raise AssertionError("expected TypeError for np.float32 -> u64")
    except TypeError:
        pass

# Keyword args and wrong arity raise TypeError
for call in (lambda: pyext_live.id_u64(v=1), lambda: pyext_live.id_u64(), lambda: pyext_live.id_u64(1, 2)):
    try:
        call()
        raise AssertionError("expected TypeError")
    except TypeError:
        pass
""")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_buffer_guards_format_endian_stride_readonly_alignment_overlap(self):
        done = _run_py_child([self.root], """
import array, ctypes, struct, pyext_live

# Valid read-only bytes and f32 array
assert pyext_live.sum_bytes(b"\\x01\\x02\\x03") == 6
assert pyext_live.sum_bytes(b"") == 0
assert pyext_live.sum_f32(array.array("f", [1.5, 2.5])) == 4.0

# Wrong format -> TypeError
for bad_buf in (array.array("d", [1.0, 2.0]), array.array("i", [1, 2]), bytes(16)):
    try:
        pyext_live.sum_f32(bad_buf)
        raise AssertionError(f"expected TypeError for {bad_buf!r}")
    except TypeError:
        pass

# Big-endian, structured, half-float ('e'), and bool ('?') buffers -> TypeError
class BigU64(ctypes.BigEndianStructure):
    _fields_ = [("v", ctypes.c_uint64)]
be_arr = (BigU64 * 2)()
be_scalar = (ctypes.c_uint64.__ctype_be__ * 2)(1, 2)
half_mv = memoryview(bytearray(8)).cast("e")
bool_mv = memoryview(bytearray(4)).cast("?")
for bad_typed in (be_arr, be_scalar):
    try:
        pyext_live.sum_sixth(0, 0, 0, 0, 0, bad_typed)
        raise AssertionError(f"expected TypeError for {bad_typed!r}")
    except TypeError:
        pass
for bad_other in (half_mv, bool_mv):
    try:
        pyext_live.sum_bytes(bad_other)
        raise AssertionError(f"expected TypeError for {bad_other.format!r}")
    except TypeError:
        pass

# Strided / non-contiguous -> ValueError
mv_strided = memoryview(array.array("Q", [1, 2, 3, 4]))[::2]
try:
    pyext_live.sum_sixth(0, 0, 0, 0, 0, mv_strided)
    raise AssertionError("expected ValueError for strided buffer")
except ValueError:
    pass

# Read-only passed to &mut [u64] -> ValueError
ro_u64 = memoryview(bytes(16)).cast("Q")
try:
    pyext_live.add_sixth_mut(0, 0, 0, 0, 0, ro_u64)
    raise AssertionError("expected ValueError for read-only buffer")
except ValueError:
    pass

# Misaligned buffer (1 mod 8) -> ValueError
class Unaligned(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("pad", ctypes.c_uint8), ("vals", ctypes.c_uint64 * 2)]
u = Unaligned()
assert (ctypes.addressof(u.vals) % 8) != 0
try:
    pyext_live.sum_sixth(0, 0, 0, 0, 0, u.vals)
    raise AssertionError("expected ValueError for misaligned buffer")
except ValueError:
    pass

# Overlapping (&[u64], &mut [u64]) and (&mut [u64], &mut [u64]) -> ValueError
arr = array.array("Q", [1, 2, 3, 4, 5, 6])
mv = memoryview(arr)
for a, b in ((mv, mv), (mv[:4], mv[2:6]), (mv[2:6], mv[:4])):
    try:
        pyext_live.copy_u64(a, b)
        raise AssertionError("expected ValueError for overlapping copy_u64")
    except ValueError:
        pass
    try:
        pyext_live.add_pair_mut(a, b)
        raise AssertionError("expected ValueError for overlapping add_pair_mut")
    except ValueError:
        pass

# Touching non-overlapping slices -> ACCEPTED
assert pyext_live.copy_u64(mv[:3], mv[3:6]) == 3
assert list(arr) == [1, 2, 3, 1, 2, 3]
assert pyext_live.add_pair_mut(mv[:3], mv[3:6]) == 3
assert list(arr) == [2, 3, 4, 3, 4, 5]

# Same read-only buffer passed twice to (&[u64], &[u64]) -> ACCEPTED
assert pyext_live.dot_ro(mv[:3], mv[:3]) == 2*2 + 3*3 + 4*4
""")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_f32_narrowing_happens_after_float_env_reset(self):
        done = _run_py_child([self.root], """
import ctypes, pyext_live

libm = ctypes.CDLL("libm.so.6")
libm.fegetround.restype = ctypes.c_int
libm.fesetround.argtypes = [ctypes.c_int]
libm.fesetround.restype = ctypes.c_int

FE_TONEAREST = 0x0
FE_UPWARD = 0x800
orig = libm.fegetround()
try:
    assert libm.fesetround(FE_UPWARD) == 0
    assert libm.fegetround() == FE_UPWARD
    got = pyext_live.id_f32(0.7)
    # 0.7 narrowed under FE_TONEAREST is 0.699999988079071; under FE_UPWARD it would be 0.7000000476837158.
    assert got == 0.699999988079071, f"got {got!r}"
    # Caller's rounding mode must be restored after return.
    assert libm.fegetround() == FE_UPWARD
finally:
    libm.fesetround(orig)
""")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_symbol_isolation_zlib_glibc_and_two_modules(self):
        done = _run_py_child([self.root], """
import zlib, pyext_live, k_one, k_two
assert zlib.adler32(b"") == 1
assert pyext_live.adler32(5, 0, 0) == 5
assert pyext_live.gnu_get_libc_release(99) == 99
assert pyext_live.args(7) == 17
assert pyext_live.self(7) == 27
assert k_one.which(10) == 11
assert k_two.which(10) == 12
""")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_no_buffer_or_refcount_leak_on_error_paths(self):
        done = _run_py_child([self.root], """
import array, sys, pyext_live

buf = bytearray(32)
mv = memoryview(buf).cast("Q")
ro = array.array("Q", [1, 2, 3, 4])

rc_mv_0 = sys.getrefcount(mv)
rc_ro_0 = sys.getrefcount(ro)
class IdxObj:
    def __init__(self, v):
        self.v = v
    def __index__(self):
        return self.v

# Use freshly allocated non-small integers and strings (never immortal small ints) so leaking
# the object returned by `__index__` increases its refcount by 2000 and fails this test.
res_u64_ok = int("1000000007")
res_u64_neg = int("-1000000009")
res_u64_big = (1 << 70) + 12345
res_u8_hi = int("1000000011")
res_i64_ok = int("-1000000013")
res_i8_oob = int("-1000000017")
res_bad_str = "not-an-int-" + str(987654321)
res_f64_ok = int("1000000019")
res_f64_big = (1 << 1100) + 7

idx_u64_ok = IdxObj(res_u64_ok)
idx_u64_neg = IdxObj(res_u64_neg)
idx_u64_big = IdxObj(res_u64_big)
idx_u8_hi = IdxObj(res_u8_hi)
idx_i64_ok = IdxObj(res_i64_ok)
idx_i8_oob = IdxObj(res_i8_oob)
idx_bad_str = IdxObj(res_bad_str)
idx_f64_ok = IdxObj(res_f64_ok)
idx_f64_big = IdxObj(res_f64_big)

tracked = [
    ("mv", mv), ("ro", ro),
    ("idx_u64_ok", idx_u64_ok), ("idx_u64_neg", idx_u64_neg),
    ("res_u64_ok", res_u64_ok), ("res_u64_neg", res_u64_neg),
    ("res_u64_big", res_u64_big), ("res_u8_hi", res_u8_hi),
    ("res_i64_ok", res_i64_ok), ("res_i8_oob", res_i8_oob),
    ("res_bad_str", res_bad_str), ("res_f64_ok", res_f64_ok),
    ("res_f64_big", res_f64_big),
]
rc0 = {name: sys.getrefcount(obj) for name, obj in tracked}

for _ in range(2000):
    assert pyext_live.id_u64(idx_u64_ok) == 1000000007
    assert pyext_live.id_i64(idx_i64_ok) == -1000000013
    assert pyext_live.id_f64(idx_f64_ok) == 1000000019.0
    for fn, arg, exc in (
        (pyext_live.id_u64, idx_u64_neg, OverflowError),
        (pyext_live.id_u64, idx_u64_big, OverflowError),
        (pyext_live.id_u8, idx_u8_hi, OverflowError),
        (pyext_live.id_i8, idx_i8_oob, OverflowError),
        (pyext_live.id_i64, idx_u64_big, OverflowError),
        (pyext_live.id_u64, idx_bad_str, TypeError),
        (pyext_live.id_i64, idx_bad_str, TypeError),
        (pyext_live.id_f64, idx_bad_str, TypeError),
        (pyext_live.id_f64, idx_f64_big, OverflowError),
    ):
        try:
            fn(arg)
            raise AssertionError(f"expected {exc.__name__}")
        except exc:
            pass
    try:
        pyext_live.copy_u64(mv, mv)
    except ValueError:
        pass
    try:
        pyext_live.copy_u64(ro, "not-a-buffer")
    except TypeError:
        pass
    try:
        pyext_live.sum_sixth(0, 0, 0, 0, 1 << 70, ro)
    except OverflowError:
        pass

for name, obj in tracked:
    got = sys.getrefcount(obj)
    assert got == rc0[name], f"refcount leak on {name}: before={rc0[name]} after={got}"
mv.release()
# Resizing bytearray fails with BufferError if any Py_buffer export was leaked.
buf.extend(b"ok")
assert len(buf) == 34
""")
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_scalars_converted_before_buffers_resize_safe(self):
        done = _run_py_child([self.root], """
import array, pyext_live

# If the buffer had been acquired before scalar conversion, array.extend() inside __index__
# or __float__ would raise BufferError (and NumPy resize(refcheck=False) would UAF).
arr_u = array.array("Q", [1, 2])
class ResizingIdx:
    def __index__(self):
        arr_u.extend([3, 4, 5])
        return 10

assert pyext_live.scale_after(arr_u, ResizingIdx()) == 5
assert list(arr_u) == [10, 20, 30, 40, 50]

arr_f = array.array("d", [1.0, 2.0])
class ResizingFloat:
    def __float__(self):
        arr_f.extend([3.0, 4.0])
        return 2.0

assert pyext_live.scale_after_f64(arr_f, ResizingFloat()) == 4
assert list(arr_f) == [2.0, 4.0, 6.0, 8.0]

try:
    import numpy as np
except ImportError:
    np = None
if np is not None:
    np_arr = np.array([1, 2, 3, 4], dtype=np.uint64)
    class NpResizingIdx:
        def __index__(self):
            np_arr.resize(4096, refcheck=False)
            return 3
    assert pyext_live.scale_after(np_arr, NpResizingIdx()) == 4096
    assert list(np_arr[:4]) == [3, 6, 9, 12]
    assert int(np_arr[4:].sum()) == 0
""")
        self.assertEqual(done.returncode, 0, done.stderr)


COMPILER = os.environ.get("RATTLE_COMPILER", "")


@unittest.skipUnless(COMPILER and _has_c_toolchain(), "needs $RATTLE_COMPILER, Linux, C compiler, and Python.h")
class PyextRealCompiler(unittest.TestCase):
    """End-to-end build-and-call tests using the real Rattle compiler (debug and --release)."""

    def _run_cr(self, cwd, *args):
        env = dict(os.environ)
        env["RATTLE_COMPILER"] = COMPILER
        return subprocess.run(
            [sys.executable, "-B", str(SCRIPT), *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            env=env,
            timeout=120,
        )

    def test_real_rattle_sixth_arg_symbol_isolation_f32_and_export_name_debug_and_release(self):
        with tempfile.TemporaryDirectory(prefix="rattle_pyext_real_") as tmp:
            work = Path(tmp)
            pkg = work / "rt_live"
            (pkg / "src").mkdir(parents=True)
            (pkg / "Rattle.json").write_text(
                json.dumps({"name": "rt_live", "version": "0.1.0", "crates": {"rt_live": {"path": "."}}}),
                encoding="utf-8",
            )
            (pkg / "src/lib.rt").write_text("""
#[unsafe(no_mangle)]
pub extern "C" fn version() -> u64 { 7 }

#[unsafe(no_mangle)]
pub extern "C" fn sum_sixth(a: u64, b: u64, c: u64, d: u64, e: u64, xs: &[u64]) -> u64 {
    let mut acc = a + b + c + d + e;
    let mut i: usize = 0;
    while i < xs.len() {
        acc = acc + xs[i];
        i = i + 1;
    }
    acc
}

#[unsafe(no_mangle)]
pub extern "C" fn scale_sixth(a: u64, b: u64, c: u64, d: u64, e: u64, xs: &mut [u64]) {
    let factor = a + b + c + d + e;
    let mut i: usize = 0;
    while i < xs.len() {
        xs[i] = xs[i] * factor;
        i = i + 1;
    }
}

#[unsafe(no_mangle)]
pub extern "C" fn adler32(a: u64, b: u64, c: u64) -> u64 {
    let _ = (b, c);
    a
}

#[unsafe(no_mangle)]
pub extern "C" fn gnu_get_libc_release(x: u64) -> u64 { x }

#[unsafe(no_mangle)]
pub extern "C" fn id_f32(x: f32) -> f32 { x }

#[unsafe(export_name = "custom_add")]
pub extern "C" fn internal_add(a: i64, b: i64) -> i64 { a + b }

pub extern "C" fn callback_only(x: u64) -> u64 { x }
""", encoding="utf-8")

            for mode_name, extra in (("debug", ()), ("release", ("--release",))):
                with self.subTest(mode=mode_name):
                    out_dir = work / ("out_" + mode_name)
                    res = self._run_cr(pkg, "pyext", "--out-dir", str(out_dir), *extra)
                    self.assertEqual(res.returncode, 0, res.stderr)
                    pkg_out = out_dir / "rt_live"
                    self.assertEqual(sorted(p.name for p in pkg_out.iterdir()),
                                     ["__init__.py", "__init__.pyi", "_rt_live.abi3.so"])

                    child = _run_py_child([out_dir], """
import array, ctypes, zlib, rt_live
assert rt_live.version() == 7
assert not hasattr(rt_live, "callback_only")
assert not hasattr(rt_live, "internal_add")
assert rt_live.custom_add(-10, 25) == 15
assert rt_live.sum_sixth(1, 2, 3, 4, 5, array.array("Q", [10, 20, 30])) == 75
assert rt_live.sum_sixth(1, 2, 3, 4, 5, array.array("Q", [])) == 15

mut_arr = array.array("Q", [2, 3, 4])
rt_live.scale_sixth(1, 1, 1, 0, 0, mut_arr)
assert list(mut_arr) == [6, 9, 12]

assert zlib.adler32(b"") == 1
assert rt_live.adler32(5, 0, 0) == 5
assert rt_live.gnu_get_libc_release(123) == 123

libm = ctypes.CDLL("libm.so.6")
libm.fegetround.restype = ctypes.c_int
libm.fesetround.argtypes = [ctypes.c_int]
libm.fesetround.restype = ctypes.c_int
orig = libm.fegetround()
try:
    assert libm.fesetround(0x800) == 0
    assert rt_live.id_f32(0.7) == 0.699999988079071
    assert libm.fegetround() == 0x800
finally:
    libm.fesetround(orig)
""")
                    self.assertEqual(child.returncode, 0, child.stderr)

    def test_two_identically_named_crates_isolated_in_one_python_process(self):
        with tempfile.TemporaryDirectory(prefix="rattle_pyext_two_") as tmp:
            work = Path(tmp)
            for sub, ret_val in (("c1", 1), ("c2", 2)):
                crate_dir = work / sub
                (crate_dir / "src").mkdir(parents=True)
                (crate_dir / "Rattle.json").write_text(
                    json.dumps({"name": "kernel", "version": "0.1.0", "crates": {"kernel": {"path": "."}}}),
                    encoding="utf-8",
                )
                (crate_dir / "src/lib.rt").write_text(
                    '#[unsafe(no_mangle)]\npub extern "C" fn which(x: u64) -> u64 { x + %d }\n' % ret_val,
                    encoding="utf-8",
                )
            for extra, tag in (([], "debug"), (["--release"], "release")):
                out_dir = work / ("out_" + tag)
                for sub, mod in (("c1", "k_one"), ("c2", "k_two")):
                    res = self._run_cr(work / sub, "pyext", "--module", mod, "--out-dir", str(out_dir), *extra)
                    self.assertEqual(res.returncode, 0, f"({tag}) " + res.stderr)
                child = _run_py_child([out_dir], """
import k_one, k_two
assert k_one.which(0) == 1
assert k_two.which(0) == 2
assert k_one.which(40) == 41
assert k_two.which(40) == 42
""")
                self.assertEqual(child.returncode, 0, f"({tag}) " + child.stderr)

    def test_python_clamp_example_builds_and_runs(self):
        example = Path(SCRIPT).resolve().parents[2] / "rattle/examples/python_clamp"
        with tempfile.TemporaryDirectory(prefix="rattle_pyext_clamp_") as tmp:
            work = Path(tmp)
            res = self._run_cr(
                example, "pyext",
                "--target-dir", str(work / "target"),
                "--out-dir", str(work / "out"),
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            child = _run_py_child([work / "out"], """
import array, python_clamp
xs = array.array("f", [-2.0, 0.5, 4.0])
assert python_clamp.clamp_f32(xs, 0.0, 1.0) == 2
assert list(xs) == [0.0, 0.5, 1.0]
assert python_clamp.sum_u64(array.array("Q", [10, 20, 30])) == 60
""")
            self.assertEqual(child.returncode, 0, child.stderr)

    def test_real_rattle_subfolder_crate_anon_param_and_skipped_export_notes(self):
        with tempfile.TemporaryDirectory(prefix="rattle_pyext_sub_") as tmp:
            work = Path(tmp)
            pkg = work / "workspace_pkg"
            (pkg / "api/src").mkdir(parents=True)
            (pkg / "Rattle.json").write_text(
                json.dumps({"name": "workspace_pkg", "version": "0.1.0", "crates": {"api": {"path": "api"}}}),
                encoding="utf-8",
            )
            (pkg / "api/src/other.rt").write_text(
                '#[unsafe(no_mangle)]\npub extern "C" fn hidden_mod_fn(x: u64) -> u64 { x + 1 }\n',
                encoding="utf-8",
            )
            (pkg / "api/src/lib.rt").write_text("""
mod other;

macro_rules! make_exp {
    ($name:ident) => {
        #[unsafe(no_mangle)]
        pub extern "C" fn $name(x: u64) -> u64 { x + 2 }
    };
}
make_exp!(from_macro);

#[unsafe(no_mangle)]
pub extern "C" fn anon_add(_: u64, x: u64) -> u64 { x + 5 }
""", encoding="utf-8")
            out_dir = work / "out"
            res = self._run_cr(pkg, "pyext", "--crate", "api", "--out-dir", str(out_dir))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("api::from_macro", res.stderr)
            self.assertIn("hidden_mod_fn", res.stderr)
            child = _run_py_child([out_dir], """
import api
assert api.anon_add(123, 7) == 12
assert not hasattr(api, "hidden_mod_fn")
assert not hasattr(api, "from_macro")
""")
            self.assertEqual(child.returncode, 0, child.stderr)

    def test_real_rattle_refuses_unsafe_fn_requires_and_reserved_symbol(self):
        cases = [
            (
                "unsafe_fn",
                '#[unsafe(no_mangle)]\npub unsafe extern "C" fn bad_at(xs: &[u64], i: usize) -> u64 { *xs.as_ptr().add(i) }\n',
                "unsafe fn",
            ),
            (
                "requires_fn",
                '#[unsafe(no_mangle)]\npub extern "C" fn bad_put(s: &mut [u64], i: usize, v: u64) requires { i < length s.now } { s[i] = v; }\n',
                "requires",
            ),
            (
                "reserved_isnan",
                '#[unsafe(export_name = "isnan")]\npub extern "C" fn check_nan(x: f64) -> bool { x != x }\n',
                "collides with reserved",
            ),
        ]
        for tag, body, expect in cases:
            with self.subTest(case=tag):
                with tempfile.TemporaryDirectory(prefix=f"rattle_pyext_{tag}_") as tmp:
                    pkg = Path(tmp) / "bad"
                    (pkg / "src").mkdir(parents=True)
                    (pkg / "Rattle.json").write_text(
                        json.dumps({"name": "bad", "version": "0.1.0", "crates": {"bad": {"path": "."}}}),
                        encoding="utf-8",
                    )
                    (pkg / "src/lib.rt").write_text(body, encoding="utf-8")
                    res = self._run_cr(pkg, "pyext", "--unchecked")
                    self.assertNotEqual(res.returncode, 0, f"expected refusal for {tag}")
                    self.assertIn(expect, res.stderr)


if __name__ == "__main__":
    unittest.main()

# Copyright 2026 The Rattle contributors
# SPDX-License-Identifier: Apache-2.0
"""python3 -B -m unittest discover -s tools/contracts -p test_callers.py"""
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

import callers


OPEN = '''error: `replace_array` has goals that its tactic doesn't prove
  --> caller/src/lib.rt:27:1
   |
27 | pub fn replace_array()
   | ^
    goal returns-clause-left, line 32 : items.new ≡ replacement

found 1 error
'''


class Compare(unittest.TestCase):
    def test_report_the_actual_postcondition_not_a_position(self):
        goals = callers.refusal(OPEN.replace('line 32', 'line 42'))
        self.assertEqual(goals, {'replace_array::returns-clause-left': 'items.new ≡ replacement'})
        good, bad = {'status': 'proved', 'goals': {}}, {'status': 'open', 'goals': goals}
        for old, new in [(good, bad), (bad, good)]:
            report, code = callers.compare(old, new)
            self.assertEqual(code, 1)
            self.assertEqual(report['observations'], [{'goal': 'replace_array::returns-clause-left',
                                                       'before': old['status'], 'after': new['status']}])

    def test_not_reported_is_not_proved(self):
        a = {'status': 'open', 'goals': {'a::returns': 'old', 'b::returns': 'same'}}
        b = {'status': 'open', 'goals': {'b::returns': 'same', 'c::returns': 'new'}}
        rows = callers.compare(a, b)[0]['observations']
        self.assertEqual([(row['goal'], row['before'], row['after']) for row in rows],
                         [('a::returns', 'open', 'not reported'), ('b::returns', 'open', 'open'),
                          ('c::returns', 'not reported', 'open')])

    def test_no_goals_after_an_error_does_not_clear_an_old_goal(self):
        for state in ['incomplete', 'timeout', 'refused']:
            self.assertEqual(callers.compare({'status': 'open', 'goals': callers.refusal(OPEN)}, {'status': state}),
                             ({'status': 'incomplete'}, 2))
        for text in [OPEN + '\nerror: unknown name\n', OPEN + '\n' + OPEN, OPEN.split('    goal')[0], 'error: wrong proof']:
            self.assertIsNone(callers.refusal(text))

    def test_a_changed_proof_is_not_a_regression_in_core(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp, 'a'), Path(tmp, 'b')
            for root in a, b:
                callers.write_tree(root / 'tests/rows', {'src/lib.rt': b'fn f() {}', 'proofs/Lib.antt': root.name.encode()})
            report = {}
            self.assertEqual(callers.review(SimpleNamespace(before=a, after=b, caller=Path('tests/rows')), report), 2)
            self.assertEqual(report, {'status': 'caller changed', 'files': ['proofs/Lib.antt']})

    @unittest.skipUnless(sys.platform.startswith('linux'), 'the release proof kit runs on Linux')
    def test_freeze_vendored_inputs_and_refuse_a_missing_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp, 'core')
            vendor = Path(tmp, 'third_party')
            root.mkdir()
            callers.write_tree(vendor, {'src/x.rt': b'first'})
            target = vendor / 'src/x.rt'
            (root / 'x.rt').symlink_to(target)
            files = callers.snapshot(root, ['*'], third_party=vendor)
            target.unlink()
            self.assertEqual(files, {'x.rt': b'first'})
            with self.assertRaises(ValueError):
                callers.snapshot(root, ['*'], third_party=vendor)

    def test_the_change_can_be_in_an_impl_not_the_forwarding_method(self):
        file = 'src/array/traits.rt'
        old = b'impl TryFrom<X> for Y { ghost try_from_gives = { kept }; }'
        change, = callers.findings({file: old}, {file: old.replace(b'kept', b'other')})
        self.assertIn('try_from_gives', change['subject'])
        self.assertEqual(change['file'], 'rattle/library/core/' + file)
        self.assertEqual(change['line'], 1)


COMPILER = '''#!%s
"""A stand-in: core's contracts are the text of its sources and specs, and `replace_array` needs the word KEPT in them."""
import sys
from pathlib import Path
step, args = sys.argv[1], sys.argv[2:]
after = lambda flag: [b for a, b in zip(args, args[1:]) if a == flag]
last = Path(args[-1]).read_text()
if step == 'contracts' and args[-1].startswith('library/core/'):
    last += ''.join(Path(a.split('=')[1]).read_text() for a in after('--antt'))
if 'BAD_' + step.upper() in last:
    sys.exit(print(%r) or 1)
if step == 'theorem':
    last += Path(after('--contracts')[0]).read_text()
    if 'KEPT' not in last:
        sys.exit(print(%r) or 1)
for name in after('--output') + after('--codegen-output') + after('--export-output'):
    if 'NO_' + step.upper() not in last:
        Path(name).write_text(last)
'''


@unittest.skipIf(sys.platform == 'win32', 'the stand-in compiler is a script')
class Review(unittest.TestCase):
    """The whole of `review`, with a stand-in for the kit and its compiler."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp, self.whole, self.count = Path(tmp.name), True, 0
        compiler = self.tmp / 'compiler'
        compiler.write_text(COMPILER % (sys.executable, OPEN, OPEN))
        compiler.chmod(0o755)
        for name in ['source/bazel/x', 'logic.hashes', 'prebuilt/checked_logic']:
            (self.tmp / 'kit' / name).parent.mkdir(parents=True, exist_ok=True)
            (self.tmp / 'kit' / name).write_text('')
        out = callers.cargo._PROVE_BIN + '/library/core/core.'
        def rule(step, kinds, *flags):
            writes = [out + kind for kind in kinds]
            words = [w for pair in zip(flags, writes) for w in pair]
            return {'label': '//library/core:core', 'writes': writes, 'args': [step, *words, 'library/core/src/lib.rt']}
        kit = SimpleNamespace(
            compiler_path=compiler, json_sha='', data={'compiler_sha256': ''}, p=lambda rel: self.tmp / 'kit' / rel,
            recipe=[rule('interface', ['rti', 'rtc'], '--output', '--codegen-output'),
                    rule('bodies', ['rtb'], '--output'), rule('contracts', ['contracts'], '--output')],
            logic_words=lambda *a: [], check_replay=lambda: None, still_whole=lambda: self.whole)
        kit.recipe[2]['args'][1:1] = ['--antt', 'Gone.antt=library/core/specs/Gone.antt']  # only the release has it
        patch = unittest.mock.patch.object(callers.cargo.Kit, 'load', lambda *a, **k: kit)
        patch.start()
        self.addCleanup(patch.stop)

    def review(self, old, new, caller='', builds=('', ''), build='rattle_library(name = "rows")'):
        self.count += 1
        root = self.tmp / str(self.count)
        for name, spec, core in (('a', old, builds[0]), ('b', new, builds[1])):
            callers.write_tree(root / name, {
                'src/lib.rt': b'', 'BUILD.bazel': core.encode(), 'specs/It.antt': spec.encode(),
                'tests/rows/src/lib.rt': caller.encode(),
                'tests/rows/BUILD.bazel': ('load("//bazel:rules.bzl", "rattle_library")\n' + build).encode()})
        (root / 'out').mkdir()
        report = {}
        args = SimpleNamespace(before=root / 'a', after=root / 'b', caller=Path('tests/rows'), out=root / 'out',
                               package=self.tmp, timeout=60)
        return callers.review(args, report), report

    def test_each_side_is_checked_with_its_own_core(self):
        for old, new, states in [('KEPT', '', ('proved', 'open')), ('', 'KEPT', ('open', 'proved'))]:
            with self.subTest(states):
                code, report = self.review(old, new)
                self.assertEqual((code, report['before']['status'], report['after']['status']), (1, *states))
        self.assertEqual(self.review('KEPT', 'KEPT')[0], 0)

    def test_a_step_that_failed_or_wrote_nothing_is_no_verdict(self):
        for word in ['BAD_TYPING', 'NO_TYPING', 'BAD_CONTRACTS', 'NO_THEOREM']:
            with self.subTest(word):
                code, report = self.review('KEPT', 'KEPT', caller='// ' + word)
                self.assertEqual((code, report['status']), (2, 'incomplete'))
                self.assertNotIn('goals', report['after'])

    def test_what_it_does_not_compare_is_refused(self):
        for how in [{'builds': ('', 'x')}, {'build': 'rattle_library(name = "rows", axioms = ["a"])'}]:
            with self.subTest(how), self.assertRaises(ValueError):
                self.review('KEPT', 'KEPT', **how)
        self.whole = False
        with self.assertRaises(ValueError):
            self.review('KEPT', 'KEPT')

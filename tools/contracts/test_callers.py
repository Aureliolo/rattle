# Copyright 2026 The Rattle contributors
# SPDX-License-Identifier: Apache-2.0
"""python3 -B -m unittest discover -s tools/contracts -p test_callers.py"""
import sys
import tempfile
import unittest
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

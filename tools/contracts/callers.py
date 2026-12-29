#!/usr/bin/env python3
# Copyright 2026 The Rattle contributors
# SPDX-License-Identifier: Apache-2.0
"""Which goals of a core-only library test opened after a change to core? (#924)

    python3 -B tools/contracts/callers.py OLD/rattle/library/core NEW/rattle/library/core \
        --package /path/to/rattle-x86_64-linux --caller tests/sequences/slice_rows --out review

Use two trusted local trees and one checked Linux release kit. --caller names the same
simple rattle_library in both (the crate name is its directory name, core its only
external dependency). No Bazel evaluation. Rebuild core's interface, bodies and contracts,
not core's proofs. Check the caller's contracts, theorem and typing from scratch. Save each
step's output and report.json. Exit 0: caller proved on both sides; 1: open goals;
2: not comparable, incomplete, or another refusal. Never a verdict for a binary.
"""
import argparse
import hashlib
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / '.github/scripts'))
import contracts  # noqa: E402

# Use the same kit checks and diagnostic parser as `cargo rattle prove`.
loader = importlib.machinery.SourceFileLoader('cargo_rattle', str(ROOT / 'stack/cargo-rattle/cargo-rattle'))
cargo = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(cargo)


def snapshot(root, patterns, *, third_party=None):
    files = {}
    for pattern in patterns:
        for path in sorted(root.glob(pattern)):
            # core links vendored .rt and .antt files into its source tree. Freeze the
            # content, not the link, and never silently omit a dangling input.
            if path.is_symlink() and not (third_party and path.is_file()
                                          and path.resolve().is_relative_to(third_party.resolve())):
                raise ValueError(f'not a regular input: {path}')
            if path.is_file():
                files[path.relative_to(root).as_posix()] = path.read_bytes()
    return files


def digest(files):
    rows = [(name, hashlib.sha256(data).hexdigest()) for name, data in sorted(files.items())]
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def findings(left, right):
    # Review leads, not a proof dependency graph. A ghost in a TryFrom impl can change
    # while the forwarding TryInto method and the text of its ensures stay unchanged.
    paths = sorted(p for p in left.keys() | right.keys() if left.get(p) != right.get(p))
    rows = []
    def side(files, old):
        entries = [('rattle/library/core/' + p, files[p].decode()) for p in paths if p in files]
        return contracts.snapshot(entries, rows, old)
    contracts.diff_snapshots(side(left, True), side(right, False), rows)
    return [row.as_json(i) for i, row in enumerate(rows, 1)]


def refusal(text):
    blocks, rest = cargo._blocks_of(text)
    goals = {}
    for block in blocks:
        entry = cargo._parse_block(block)
        if entry['severity'] != 'error':
            continue
        match = cargo._GOALS_HEAD.fullmatch(entry['message'])
        if not match:
            return None
        name = match[1]
        parsed = cargo._parse_goals(entry['body'], name)
        if not parsed:
            return None
        for goal in parsed:
            key = name + '::' + goal['name']
            if key in goals:
                return None
            goals[key] = goal['text']
    if any(cargo._BLOCK_HEAD.match(line) for line in rest):
        return None
    return goals or None


def compare(before, after):
    if any(side['status'] not in ('proved', 'open') for side in (before, after)):
        return {'status': 'incomplete'}, 2
    old, new = before['goals'], after['goals']
    # Absence from a failed run is not proof, even when we got other goals back.
    rows = []
    for key in sorted(old.keys() | new.keys()):
        def state(side):
            if key in side['goals']:
                return 'open'
            return 'proved' if side['status'] == 'proved' else 'not reported'
        rows.append({'goal': key, 'before': state(before), 'after': state(after)})
    return {'status': 'compared', 'observations': rows}, int(bool(old or new))


def write_tree(root, files):
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def antt(folder):
    return [word for p in sorted(folder.rglob('*.antt'))
            for word in ('--antt', f'{p.relative_to(folder)}={p}')]


def check(kit, core, caller, name, logs, work, timeout):
    logs.mkdir()
    write_tree(work / 'library/core', core)
    write_tree(work / 'caller', caller)
    for p in kit.p('source').iterdir():
        if p.name != 'library':
            (work / p.name).symlink_to(p, target_is_directory=True)
    out = Path(cargo._PROVE_BIN)
    (work / out / 'bazel').mkdir(parents=True)
    for path in ('logic.hashes', 'prebuilt/checked_logic'):
        (work / out / 'bazel' / Path(path).name).symlink_to(kit.p(path))
    lib = out / 'library/core'
    (work / lib).mkdir(parents=True)
    recipe = {s['args'][0]: s for s in kit.recipe if s['label'] == '//library/core:core'}
    result = {'status': 'incomplete', 'core': digest(core), 'steps': []}

    def step(label, args, outputs):
        log = logs / (label + '.log')
        item = {'step': label, 'log': str(log)}
        result['steps'].append(item)
        with log.open('wb') as stream:
            try:
                cmd = subprocess.run([kit.compiler_path, *args], cwd=work, stdout=stream,
                                     stderr=subprocess.STDOUT, timeout=timeout)
            except subprocess.TimeoutExpired:
                result['status'] = 'timeout'
                return False
        item['exit'] = cmd.returncode
        if cmd.returncode == 0:
            missing = [str(p) for p in outputs if not (work / p).is_file()]
            if not missing:
                return True
            item['missing'] = missing
        elif cmd.returncode == 1:
            result['status'] = 'refused'
            if label == 'theorem':
                goals = refusal(log.read_text(encoding='utf-8', errors='replace'))
                if goals:
                    result.update(status='open', goals=goals)
        return False

    for kind in ('interface', 'bodies', 'contracts'):
        rule = recipe[kind]
        args = rule['args']
        if kind == 'contracts':
            # The set of spec and impl files belongs to the revision, not the release.
            args = [a for i, a in enumerate(args) if a != '--antt' and not (i and args[i-1] == '--antt')]
            specs = []
            for p in sorted(core):
                if p.endswith('.antt'):
                    rel = p.removeprefix('specs/') if p.startswith('specs/') else '../' + p
                    specs += ['--antt', f'{rel}=library/core/{p}']
            args[-1:-1] = specs
        if not step('core-' + kind, args, [p for p in rule['writes'] if not p.endswith('.cache')]):
            return result

    base = ['--crate-name', name, '--library-crates', 'core', '--threads', '1',
            *kit.logic_words(False, work), '--logic-hashes', out / 'bazel/logic.hashes',
            '--checked-logic', out / 'bazel/checked_logic', '--contracts', lib / 'core.contracts']
    inputs = [*base, '--interface', lib / 'core.rti', '--codegen-interface', lib / 'core.rtc', '--untracked']
    source = 'caller/src/lib.rt'
    if not step('contracts', ['contracts', *inputs, *antt(work / 'caller/specs'), '--output', 'caller.contracts', source], ['caller.contracts']):
        return result
    if not step('theorem', ['theorem', *inputs, '--contracts', 'caller.contracts', *antt(work / 'caller/proofs'),
                            '--then-typing', '--output', 'caller.theorem', source], ['caller.theorem']):
        return result
    if step('typing', ['typing', *base, '--output', 'caller.typing', 'caller.theorem'], ['caller.typing']):
        result.update(status='proved', goals={})
    return result


def review(args, report):
    if args.caller.is_absolute() or '..' in args.caller.parts or not re.fullmatch('[a-z][a-z0-9_]*', args.caller.name):
        raise ValueError('expected a relative path to a core test crate')
    roots = args.before, args.after
    callers = [snapshot(root / args.caller, ['**/*']) for root in roots]
    if callers[0] != callers[1]:
        report.update(status='caller changed', files=sorted(p for p in callers[0].keys() | callers[1].keys()
                                                           if callers[0].get(p) != callers[1].get(p)))
        return 2
    caller = callers[0]
    if 'src/lib.rt' not in caller or 'BUILD.bazel' not in caller or any(p.startswith('lemmas/') for p in caller):
        raise ValueError('expected a core-only library without a separate lemmas tree')
    build = re.sub(rb'#.*', b'', caller['BUILD.bazel']).decode()
    if not re.fullmatch(r'\s*load\(\s*"//bazel:rules.bzl"\s*,\s*"rattle_library"\s*\)\s*'
                        rf'rattle_library\(\s*name\s*=\s*"{args.caller.name}"\s*,?\s*\)\s*', build):
        raise ValueError('unsupported caller build settings; expected just rattle_library(name = "...")')
    inputs = ['src/**/*', 'specs/**/*.antt', 'proofs/Impls.antt', 'proofs/Impls/*.antt', 'BUILD.bazel']
    cores = [snapshot(root, inputs, third_party=root.parent / 'third_party') for root in roots]
    if cores[0].get('BUILD.bazel') != cores[1].get('BUILD.bazel'):
        raise ValueError('the core build changed; this tool holds the recipe fixed')
    kit = cargo.Kit.load(SimpleNamespace(exe=args.package.resolve() / 'rattle'), sealed=False)
    kit.check_replay()
    report.update(caller=str(args.caller), caller_digest=digest(caller), kit=kit.json_sha,
                  compiler=kit.data['compiler_sha256'], changed_contracts=findings(*cores))
    for side, core in zip(('before', 'after'), cores):
        with tempfile.TemporaryDirectory(prefix='callers-') as work:
            report[side] = check(kit, core, caller, args.caller.name, args.out / side, Path(work), args.timeout)
    if not kit.still_whole():
        raise ValueError('the proof kit or compiler changed during the comparison')
    comparison, code = compare(report['before'], report['after'])
    report.update(comparison)
    return code


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ['before', 'after']:
        p.add_argument(name, type=Path)
    for name in ['package', 'caller', 'out']:
        p.add_argument('--' + name, type=Path, required=True)
    p.add_argument('--timeout', type=int, default=300, help='seconds per compiler step')
    args = p.parse_args()
    if args.timeout <= 0 or args.out.exists():
        p.error('use a positive timeout and a new output directory')
    args.out.mkdir(parents=True)
    report = {'status': 'incomplete', 'scope': 'caller theorem and typing only; core contracts assumed'}
    try:
        code = review(args, report)
    except (OSError, ValueError, SystemExit) as exc:
        report['error'] = str(exc)
        code = 2
    data = json.dumps(report, indent=2, ensure_ascii=False)
    (args.out / 'report.json').write_text(data + '\n', encoding='utf-8')
    print(data)
    return code


if __name__ == '__main__':
    sys.exit(main())

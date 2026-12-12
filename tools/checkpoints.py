#!/usr/bin/env python3
"""Verify a portable LoopPoint package and prepare per-representative EMU configs."""
import argparse
from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import sys


def read(path):
    return json.loads(Path(path).read_text())


def local(root, relative):
    root = Path(root).resolve()
    path = Path(relative)
    if path.is_absolute() or '..' in path.parts:
        raise ValueError('unsafe package path: ' + relative)
    result = (root / path).resolve()
    if not result.is_relative_to(root):
        raise ValueError('package symlink escapes root: ' + relative)
    return result


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def marker_issues(case, counts):
    issues = []
    w = case['W']
    if counts.get(int(w['pc'], 0), 0) != int(w['count']) - 1:
        issues.append('W_BASELINE_MISMATCH')
    for label in ['S', 'E']:
        marker = case[label]
        if marker['kind'] != 'pc':
            raise ValueError('plain PC/count marker required')
        if counts.get(int(marker['pc'], 0), 0) >= int(marker['count']):
            issues.append(label + '_ALREADY_PASSED')
    s, e = case['S'], case['E']
    if s['pc'] == e['pc'] and int(s['count']) >= int(e['count']):
        issues.append('SHARED_PC_ORDER_INVALID')
    return issues


def verify(root):
    root = Path(root).resolve()
    manifest = read(root / 'manifest.json')
    if manifest['schema_version'] != 1 or manifest['harts'] != 2:
        raise ValueError('unsupported manifest')
    artifacts = {a['path']: a for a in manifest['artifacts']}
    if len(artifacts) != len(manifest['artifacts']):
        raise ValueError('duplicate artifact paths')
    for relative, item in artifacts.items():
        path = local(root, relative)
        if path.stat().st_size != item['size'] or digest(path) != item['sha256']:
            raise ValueError('artifact changed: ' + relative)
    ids, images, workloads, weights, blocked = set(), set(), set(), defaultdict(float), []
    for case in manifest['cases']:
        w = case['workload']
        if case['case_id'] != w + '/' + str(case['representative']) or w in ('.', '..') or Path(w).name != w:
            raise ValueError('invalid representative identity')
        if case['case_id'] in ids:
            raise ValueError('duplicate representative')
        ids.add(case['case_id'])
        workloads.add(w)
        images.add(case['checkpoint']['path'])
        weights[w] += case['cluster_weight']
        for name in ['checkpoint', 'marker_snapshot', 'restorer', 'exclusions']:
            if artifacts.get(case[name]['path']) != case[name]:
                raise ValueError('case artifact not in manifest')
        counts = {int(pc, 0): int(n) for pc, n in read(local(root, case['marker_snapshot']['path']))['pc_counts'].items()}
        issues = marker_issues(case, counts)
        if issues != case['blocked_reasons']:
            raise ValueError('changed endpoint validation: ' + case['case_id'])
        if issues:
            blocked.append({'case_id': case['case_id'], 'errors': issues})
    if (len(ids) != manifest['representatives'] or len(images) != manifest['unique_checkpoints']
            or len(workloads) != manifest['programs'] or blocked != manifest['blocked_cases']
            or any(not math.isclose(x, 1, abs_tol=1e-6) for x in weights.values())):
        raise ValueError('manifest population/weight mismatch')
    return manifest


def config(root, case, counts, output, no_diff, instruction_layout=None, exclusions=None):
    result = {'version': 3, 'region': int(case['representative']),
              'app_begin': case['app_begin'], 'app_end': case['app_end'],
              'warmup_regions': case['warmup_regions'], 'output': str(output),
              'effective_diagnostics': 1 if exclusions else 0}
    if exclusions:
        result['effective_exclude_ranges'] = str(Path(exclusions).resolve())
    for prefix, label in [('start', 'S'), ('end', 'E')]:
        marker = case[label]
        result.update({prefix + '_pc': marker['pc'], prefix + '_count': int(marker['count']),
                       prefix + '_baseline': counts.get(int(marker['pc'], 0), 0),
                       prefix + '_kind': 'pc', prefix + '_target': '0x0'})
    for key in ['expected_warmup_effective', 'expected_measurement_effective']:
        if case.get(key) is not None:
            result[key] = case[key]
    if no_diff:
        layout = Path(instruction_layout) if instruction_layout else local(root, 'workloads/' + case['workload'] + '/instruction-layout.tsv')
        if not layout.is_file():
            raise ValueError('no-diff requires --instruction-layout from the matching ELF')
        result['instruction_layout'] = str(layout.resolve())
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--prepare', type=Path)
    parser.add_argument('--workloads', default='')
    parser.add_argument('--no-diff', action='store_true')
    parser.add_argument('--catalog', type=Path, help='portable catalog/SET.json for a checkpoint-only mirror')
    parser.add_argument('--case', help='representative ID such as fft/0')
    parser.add_argument('--config-out', type=Path)
    parser.add_argument('--instruction-layout', type=Path, help='required by DUT-only mode; must match pinned ELF')
    parser.add_argument('--exclusions', type=Path, help='optional local sync PC-range map for effective-work diagnostics')
    args = parser.parse_args()
    try:
        root = args.root.resolve()
        if args.catalog:
            if not args.case or not args.config_out:
                raise ValueError('--catalog mode requires --case and --config-out')
            manifest = read(args.catalog)
            matches = [c for c in manifest['cases'] if c['case_id'] == args.case]
            if len(matches) != 1:
                raise ValueError('representative not found or duplicated in catalog')
            case = matches[0]
            if case['blocked_reasons']:
                raise ValueError('representative blocked: ' + ','.join(case['blocked_reasons']))
            for key in ['checkpoint', 'marker_snapshot', 'restorer']:
                item = case[key]
                path = local(root, item['path'])
                if path.stat().st_size != item['size'] or digest(path) != item['sha256']:
                    raise ValueError('uploaded checkpoint support artifact changed: ' + item['path'])
            counts = {int(pc, 0): int(n) for pc, n in read(local(root, case['marker_snapshot']['path']))['pc_counts'].items()}
            issues = marker_issues(case, counts)
            if issues:
                raise ValueError('W marker baseline mismatch: ' + ','.join(issues))
            output = args.config_out.resolve()
            output.parent.mkdir(parents=True, exist_ok=True)
            values = config(root, case, counts, output.parent/'region-end.json', args.no_diff,
                            args.instruction_layout, args.exclusions)
            if (output.parent/'region-end.json').exists():
                raise ValueError('receipt exists; choose a fresh run directory')
            with output.open('x') as stream:
                stream.write(''.join(f'{key} {value}\n' for key, value in values.items()))
            print(json.dumps({'status':'REGION_CONFIG_READY','case_id':args.case,
                              'checkpoint':str(local(root,case['checkpoint']['path'])),
                              'restorer':str(local(root,case['restorer']['path'])),
                              'marker_snapshot':str(local(root,case['marker_snapshot']['path'])),
                              'config':str(output),'differential_checking':not args.no_diff,
                              'effective_work_filtering_configured':bool(args.exclusions)},indent=2))
            return 0
        manifest = verify(root)
        selected = set(filter(None, (w.strip() for w in args.workloads.split(',')))) or set(manifest['workloads'])
        if not selected <= set(manifest['workloads']):
            raise ValueError('unknown workload')
        cases = [c for c in manifest['cases'] if c['workload'] in selected]
        prepared = []
        if args.prepare:
            out = args.prepare.resolve()
            out.mkdir(parents=True, exist_ok=False)
            for case in cases:
                if case['blocked_reasons']:
                    continue
                directory = out / case['case_id']
                directory.mkdir(parents=True)
                counts = {int(pc, 0): int(n) for pc, n in read(local(root, case['marker_snapshot']['path']))['pc_counts'].items()}
                values = config(root, case, counts, directory / 'region-end.json', args.no_diff, args.instruction_layout, args.exclusions)
                path = directory / 'region.cfg'
                path.write_text(''.join(f'{k} {v}\n' for k, v in values.items()))
                prepared.append({'case_id': case['case_id'], 'config': str(path),
                                 'image': str(local(root, case['checkpoint']['path'])),
                                 'restorer': str(local(root, case['restorer']['path'])),
                                 'multiplier': case['multiplier'], 'cluster_weight': case['cluster_weight']})
            (out / 'plan.json').write_text(json.dumps(prepared, indent=2) + '\n')
        print(json.dumps({'status': 'ARTIFACTS_VERIFIED', 'set': manifest['id'], 'selected': len(cases),
                          'blocked': [c['case_id'] for c in cases if c['blocked_reasons']],
                          'prepared': len(prepared), 'performance_accuracy_validated': False}, indent=2))
    except (OSError, ValueError, KeyError) as error:
        print('CHECKPOINT_ERROR: ' + str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

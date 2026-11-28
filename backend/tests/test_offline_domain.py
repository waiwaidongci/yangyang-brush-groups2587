"""离线整数选模包的领域校验：量化、溢出、一致性、打平与打包确定性。"""
import math

from src.domain.fixtures import demo_rows
from src.domain.offline import (BITS_CANDIDATES, INT32_MAX, SCALE_CANDIDATES, grid_for, integer_model,
                                machine_assign, model_spec, quantize, select_package, serialize,
                                verify_consistency)
from src.domain.project import fit_model, parameters


def make_spec(settings=None):
    rows, config, data, trial, trials = fit_model(demo_rows(), settings or {})
    return rows, model_spec(rows, config, trial)


def test_quantize_round_half_up_and_clamp_grid():
    assert quantize(2.005, 2.0, 0.01) == 1      # 恰半进位
    assert quantize(2.004, 2.0, 0.01) == 0
    assert quantize(119.999, 2.0, 0.01) == 11800
    grid = grid_for('bristle_length_mm', 0.01)
    assert grid.levels == 11801 and grid.bits == 14
    assert grid.bits in BITS_CANDIDATES['bristle_length_mm']
    assert (grid.levels - 1).bit_length() <= grid.bits


def test_selected_package_is_qualified_and_int32_safe():
    _, spec = make_spec()
    package, summary = select_package(spec)
    assert package is not None and summary['qualified'] == 1
    content = package.content
    assert content['verification']['consistent'] is True
    assert content['verification']['worst_case'] <= INT32_MAX
    assert content['verification']['max_distance'] <= INT32_MAX
    assert len(package.blob) == content['size_bytes']
    # 选中最字节：重新核算全部候选，不存在更小的合格包
    scales = content['scales']
    assert scales == {'bristle_length_mm': 0.02, 'bundle_diameter_mm': 0.02, 'bristle_count': 1}


def test_package_build_is_deterministic():
    _, spec = make_spec()
    first, _ = select_package(spec)
    second, _ = select_package(spec)
    assert first.digest == second.digest and first.blob == second.blob


def test_coarse_scales_fail_consistency():
    _, spec = make_spec()
    model = integer_model(spec, (0.5, 0.1, 20))
    assert model is not None
    assert not verify_consistency(spec, model).consistent


def test_machine_assign_tie_takes_smallest_group():
    content = {
        'groups': ['G01', 'G02'],
        'penalty': 8,
        'dimensions': {
            'bristle_length_mm': {'base': 2.0, 'step': 0.1, 'levels': 1180, 'coefficient': 1},
            'bundle_diameter_mm': {'base': 0.5, 'step': 0.1, 'levels': 195, 'coefficient': 1},
            'bristle_count': {'base': 5.0, 'step': 1.0, 'levels': 1995, 'coefficient': 1},
        },
        'dictionaries': {'material': ['甲', '乙'], 'process_use': ['丙']},
        'centers': [
            {'group': 'G01', 'quantized': [10, 10, 10], 'material_index': 0, 'use_index': 0},
            {'group': 'G02', 'quantized': [10, 10, 10], 'material_index': 0, 'use_index': 0},
        ],
    }
    row = {'bristle_length_mm': 3.0, 'bundle_diameter_mm': 1.5, 'bristle_count': 15,
           'material': '甲', 'process_use': '丙'}
    group, distances = machine_assign(content, row)
    assert group == 'G01' and distances == {'G01': 0, 'G02': 0}


def test_constant_column_gets_zero_coefficient():
    rows = []
    for index in range(24):
        group = index // 6
        rows.append({
            'id': f'T-{index:03d}',
            'bristle_length_mm': 10.0 + group * 20 + (index % 6) * 0.1,
            'bundle_diameter_mm': 2.0 + group * 3 + (index % 6) * 0.05,
            'bristle_count': 100,
            'material': '棕榈纤维' if group % 2 == 0 else '尼龙610',
            'process_use': '细槽清扫' if group < 2 else '边缘去屑',
        })
    fitted_rows, config, data, trial, trials = fit_model(rows, {'groups': 2})
    spec = model_spec(fitted_rows, config, trial)
    assert spec.stds[2] == 0.0
    package, _ = select_package(spec)
    assert package is not None
    assert package.content['dimensions']['bristle_count']['coefficient'] == 0
    assert package.content['verification']['consistent'] is True


def test_overflow_rejects_extreme_spread():
    # 露毛长度几乎恒定（标准差极小），全量程量化后任何精度因子都会溢出 int32
    rows = []
    for index in range(24):
        group = index // 12
        rows.append({
            'id': f'T-{index:03d}',
            'bristle_length_mm': 10.0 + (index % 2) * 0.001,
            'bundle_diameter_mm': 2.0 + group * 8 + (index % 6) * 0.1,
            'bristle_count': 100 + group * 500 + (index % 6) * 5,
            'material': '棕榈纤维' if group == 0 else '尼龙610',
            'process_use': '细槽清扫' if group == 0 else '边缘去屑',
        })
    fitted_rows, config, data, trial, trials = fit_model(rows, {'groups': 2})
    spec = model_spec(fitted_rows, config, trial)
    package, summary = select_package(spec)
    assert package is None
    assert summary['overflow'] > 0
    assert summary['qualified'] == 0


def test_machine_assign_matches_original_model_on_ledger():
    rows, spec = make_spec()
    package, _ = select_package(spec)
    keys = ('bristle_length_mm', 'bundle_diameter_mm', 'bristle_count')
    for row in rows:
        group, _ = machine_assign(package.content, row)
        float_distance = []
        for g in range(len(spec.groups)):
            total = sum(((row[key] - spec.centers[g][x]) / spec.stds[x]) ** 2 if spec.stds[x] else 0.0
                        for x, key in enumerate(keys))
            total += spec.weight * ((row['material'] != spec.modes[g][0])
                                    + (row['process_use'] != spec.modes[g][1]))
            float_distance.append(total)
        assert group == spec.groups[min(range(len(spec.groups)), key=float_distance.__getitem__)]

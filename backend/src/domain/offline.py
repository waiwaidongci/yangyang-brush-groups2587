"""植毛机离线选模包：把获批的混合模型压成整数模型，供断网机台给新刷束选模。

机台算法（全部使用有符号 32 位整数）：

1. 量化 ``q_x = clamp(floor((x - base_x) / step_x + 0.5), 0, levels_x - 1)``；
2. 距离 ``D_g = Σ_x A_x · (q_x − Q_gx)² + B · 类别失配数``；
3. 归组取距离最小的组，打平取最小组号。

``A_x``、``B`` 由公共精度因子 ``S`` 决定：``B = S``、``A_x = round(S · (step_x / 标准差_x)² / γ)``，
于是 ``D_g ≈ (S / γ) · 原模型距离``。``S`` 取满足整条距离计算不溢出 int32 的最大 2 的幂，
溢出上界按规格全量程的最坏情况闭合式核算。常量列（标准差为 0）系数为 0，与原模型一致。

合格性：把长度、束径、根数的台账实测组合与毛料、用途的取值逐项组合，逐一比较机上整数
归组与原模型（浮点）归组，打平都取最小组号，须完全一致。包体按给定刻度与位宽候选生成，
在合格包中选字节最少者；字节相同取刻度更细者。
"""
import hashlib
import math
import struct
from dataclasses import dataclass
from itertools import product
from statistics import fmean

from .diagnostics import display_group_codes
from .schema import CATEGORIES, DIMENSIONS

INT32_MAX = 2 ** 31 - 1
PACKAGE_VERSION = 1
PACKAGE_MAGIC = b'LSP1'

# 各规格给定的刻度候选（毫米 / 根）与位宽候选（位）
SCALE_CANDIDATES = {
    'bristle_length_mm': (0.5, 0.2, 0.1, 0.05, 0.02, 0.01),
    'bundle_diameter_mm': (0.1, 0.05, 0.02, 0.01, 0.005),
    'bristle_count': (20, 10, 5, 2, 1),
}
BITS_CANDIDATES = {
    'bristle_length_mm': (8, 10, 12, 14, 16),
    'bundle_diameter_mm': (8, 10, 12, 14, 16),
    'bristle_count': (6, 8, 10, 12, 14, 16),
}

OFFLINE_SPEC = {
    'scale_candidates': {key: list(values) for key, values in SCALE_CANDIDATES.items()},
    'bits_candidates': {key: list(values) for key, values in BITS_CANDIDATES.items()},
    'package_version': PACKAGE_VERSION,
    'int32_max': INT32_MAX,
    'tie_break': '距离打平取最小组号',
    'verification': '台账实测数值组合 × 毛料用途取值逐项组合，机上归组须与原模型一致',
    'selection': '合格包中选字节最少者，超设备容量拒绝下发',
}

DIMENSION_KEYS = list(DIMENSIONS)
CATEGORY_KEYS = list(CATEGORIES)


def f32(value):
    """打包用的 float32 数值（转回 float64 后参与全部核算，机台与校验口径一致）。"""
    return struct.unpack('<f', struct.pack('<f', value))[0]


def quantize(value, base, step):
    """round-half-up 量化；机上与校验共用同一函数，结果逐点一致。"""
    return int(math.floor((value - base) / step + 0.5 + 1e-9))


@dataclass(frozen=True)
class ModelSpec:
    """获批模型压包所需的全部信息，组序按交接单组号（G01…）排列。"""
    groups: tuple
    means: tuple
    stds: tuple
    centers: tuple          # 原始量纲的组中心 m_gx
    modes: tuple            # 各组（毛料, 用途）众数
    weight: float           # 类别失配权重 γ
    materials: tuple
    uses: tuple
    points: tuple           # 台账实测数值三元组（去重排序）


def model_spec(rows, config, trial):
    k = config['groups']
    codes = display_group_codes(rows, trial)
    order = sorted(range(k), key=lambda group: codes[group])
    columns = [[row[key] for row in rows] for key in DIMENSION_KEYS]
    means = tuple(fmean(column) for column in columns)
    stds = tuple(
        math.sqrt(fmean((value - mean) ** 2 for value in column)) if min(column) != max(column) else 0.0
        for column, mean in zip(columns, means))
    centers = tuple(
        tuple(means[x] + trial.centers[group].numeric[x] * stds[x] for x in range(len(DIMENSION_KEYS)))
        for group in order)
    modes = tuple(trial.centers[group].categorical for group in order)
    points = sorted({tuple(row[key] for key in DIMENSION_KEYS) for row in rows})
    return ModelSpec(
        groups=tuple(codes[group] for group in order), means=means, stds=stds,
        centers=centers, modes=modes, weight=config['category_weight'],
        materials=tuple(sorted({row['material'] for row in rows})),
        uses=tuple(sorted({row['process_use'] for row in rows})),
        points=tuple(points))


@dataclass(frozen=True)
class Grid:
    base: float
    step: float
    levels: int
    bits: int


@dataclass(frozen=True)
class IntegerModel:
    grids: tuple
    coefficients: tuple     # A_x
    penalty: int            # B，等于精度因子 S
    centers: tuple          # 各组量化中心 Q_gx
    worst_case: int         # 全量程最坏情况距离（闭合式上界）


def grid_for(key, scale):
    _, low, high = DIMENSIONS[key]
    step = f32(scale)
    levels = int((high - low) / step) + 1
    needed = (levels - 1).bit_length()
    fitting = [bits for bits in BITS_CANDIDATES[key] if bits >= needed]
    if not fitting:
        return None
    return Grid(f32(low), step, levels, min(fitting))


def integer_model(spec, scales):
    """按一组刻度候选压缩整数模型；无法满足 int32 不溢出时返回 None。"""
    grids = tuple(grid_for(key, scale) for key, scale in zip(DIMENSION_KEYS, scales))
    if any(grid is None for grid in grids):
        return None
    ratio = [(grids[x].step / spec.stds[x]) ** 2 / spec.weight if spec.stds[x] > 0 else 0.0
             for x in range(len(DIMENSION_KEYS))]
    # 精度因子 S：闭合式最坏情况 Σ A_x·Δmax_x² + 2B ≤ INT32_MAX 下的最大 2 的幂
    work = sum(ratio[x] * (grids[x].levels - 1) ** 2 for x in range(len(DIMENSION_KEYS))) + 2.0
    factor = 2 ** int(math.floor(math.log2(INT32_MAX / work))) if work <= INT32_MAX else 0
    while factor >= 1:
        coefficients = tuple(round(factor * ratio[x]) for x in range(len(DIMENSION_KEYS)))
        centers = tuple(
            tuple(min(max(quantize(center, grids[x].base, grids[x].step), 0), grids[x].levels - 1)
                  for x, center in enumerate(group_center))
            for group_center in spec.centers)
        spans = [max(max(center[x] for center in centers), grids[x].levels - 1 - min(center[x] for center in centers))
                 for x in range(len(DIMENSION_KEYS))]
        worst = sum(coefficients[x] * spans[x] ** 2 for x in range(len(DIMENSION_KEYS))) + factor * 2
        if all(span ** 2 <= INT32_MAX for span in spans) and worst <= INT32_MAX:
            return IntegerModel(grids, coefficients, factor, centers, worst)
        factor //= 2
    return None


@dataclass(frozen=True)
class Verification:
    consistent: bool
    cases: int
    max_distance: int


def verify_consistency(spec, model):
    """逐项组合台账实测数值与类别取值：机上归组须与原模型一致，打平取最小组号。"""
    k = len(spec.groups)
    pairs = [(material, use) for material in spec.materials for use in spec.uses]
    mismatch = [[(material != modes[0]) + (use != modes[1]) for modes in spec.modes]
                for material, use in pairs]
    checked = 0
    max_distance = 0
    for point in spec.points:
        quantized = [min(max(quantize(point[x], model.grids[x].base, model.grids[x].step), 0),
                         model.grids[x].levels - 1) for x in range(len(DIMENSION_KEYS))]
        float_cost = [sum(((point[x] - center[x]) / spec.stds[x]) ** 2 if spec.stds[x] > 0 else 0.0
                          for x in range(len(DIMENSION_KEYS))) for center in spec.centers]
        int_cost = [sum(model.coefficients[x] * (quantized[x] - center[x]) ** 2
                        for x in range(len(DIMENSION_KEYS))) for center in model.centers]
        for misses in mismatch:
            float_distance = [float_cost[group] + spec.weight * misses[group] for group in range(k)]
            int_distance = [int_cost[group] + model.penalty * misses[group] for group in range(k)]
            max_distance = max(max_distance, max(int_distance))
            checked += 1
            if min(range(k), key=float_distance.__getitem__) != min(range(k), key=int_distance.__getitem__):
                return Verification(False, checked, max_distance)
    return Verification(True, checked, max_distance)


def serialize(spec, model):
    """确定性二进制包体；包长即字节数，用于容量核对与摘要。"""
    blob = bytearray(PACKAGE_MAGIC)
    blob += bytes((PACKAGE_VERSION, len(spec.groups), 0, 0))
    for x in range(len(DIMENSION_KEYS)):
        grid = model.grids[x]
        blob += struct.pack('<ffHBBi', grid.step, grid.base, grid.levels, grid.bits, 0,
                            model.coefficients[x])
    blob += struct.pack('<i', model.penalty)
    for labels in (spec.materials, spec.uses):
        blob += bytes((len(labels),))
        for label in labels:
            encoded = label.encode('utf-8')
            blob += bytes((len(encoded),)) + encoded
    for group, center in enumerate(model.centers):
        for x in range(len(DIMENSION_KEYS)):
            blob += center[x].to_bytes((model.grids[x].bits + 7) // 8, 'little')
        blob += bytes((spec.materials.index(spec.modes[group][0]),
                       spec.uses.index(spec.modes[group][1])))
    return bytes(blob)


@dataclass(frozen=True)
class Package:
    digest: str
    blob: bytes
    content: dict


def package_content(spec, model, verification, size, digest):
    dimensions = {}
    for x, key in enumerate(DIMENSION_KEYS):
        grid = model.grids[x]
        dimensions[key] = {'base': grid.base, 'step': grid.step, 'levels': grid.levels,
                           'bits': grid.bits, 'coefficient': model.coefficients[x]}
    return {
        'version': PACKAGE_VERSION,
        'groups': list(spec.groups),
        'weight': spec.weight,
        'penalty': model.penalty,
        'dimensions': dimensions,
        'dictionaries': {CATEGORY_KEYS[0]: list(spec.materials), CATEGORY_KEYS[1]: list(spec.uses)},
        'centers': [
            {'group': spec.groups[group], 'quantized': list(model.centers[group]),
             'material_index': spec.materials.index(spec.modes[group][0]),
             'use_index': spec.uses.index(spec.modes[group][1]),
             'material': spec.modes[group][0], 'process_use': spec.modes[group][1]}
            for group in range(len(spec.groups))],
        'verification': {'consistent': verification.consistent, 'cases': verification.cases,
                         'max_distance': verification.max_distance,
                         'worst_case': model.worst_case, 'int32_max': INT32_MAX},
        'size_bytes': size,
        'digest': digest,
    }


def select_package(spec):
    """枚举刻度与位宽候选，返回（合格且字节最少的包, 候选核算摘要）。"""
    summary = {'candidates': 0, 'overflow': 0, 'inconsistent': 0, 'qualified': 0}
    candidates = []
    for scales in product(*(SCALE_CANDIDATES[key] for key in DIMENSION_KEYS)):
        model = integer_model(spec, scales)
        if model is None:
            summary['overflow'] += 1
            continue
        blob = serialize(spec, model)
        candidates.append((len(blob), scales, model, blob))
    candidates.sort(key=lambda item: (item[0], item[1]))
    for size, scales, model, blob in candidates:
        summary['candidates'] += 1
        verification = verify_consistency(spec, model)
        if not verification.consistent:
            summary['inconsistent'] += 1
            continue
        summary['qualified'] += 1
        digest = hashlib.sha256(blob).hexdigest()
        content = package_content(spec, model, verification, size, digest)
        content['scales'] = dict(zip(DIMENSION_KEYS, scales))
        return Package(digest, blob, content), summary
    return None, summary


def machine_assign(content, row):
    """机上整数选模：按包内整数模型给新刷束归组，打平取最小组号。"""
    quantized = []
    for key in DIMENSION_KEYS:
        grid = content['dimensions'][key]
        quantized.append(min(max(quantize(row[key], grid['base'], grid['step']), 0), grid['levels'] - 1))
    dictionaries = content['dictionaries']
    try:
        material = dictionaries[CATEGORY_KEYS[0]].index(row['material'])
        use = dictionaries[CATEGORY_KEYS[1]].index(row['process_use'])
    except ValueError:
        raise ValueError('毛料或用途不在选模包字典内，无法离线归组') from None
    distances = []
    for center in content['centers']:
        total = sum(content['dimensions'][key]['coefficient'] * (quantized[x] - center['quantized'][x]) ** 2
                    for x, key in enumerate(DIMENSION_KEYS))
        total += content['penalty'] * ((material != center['material_index']) + (use != center['use_index']))
        distances.append(total)
    best = min(range(len(distances)), key=distances.__getitem__)
    return content['groups'][best], dict(zip(content['groups'], distances))

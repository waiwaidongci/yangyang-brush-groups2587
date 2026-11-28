import hashlib
import json

from fastapi import HTTPException
from sqlalchemy import select

from src.constants.workflow import Decision, DeploymentStatus, RunStatus
from src.domain.offline import machine_assign, model_spec, select_package
from src.domain.project import fit_model
from src.domain.schema import CATEGORIES, DIMENSIONS, number_cell, text_cell
from src.models.dataset import Dataset
from src.models.offline import Deployment, DeviceState, OfflinePackage
from src.models.review import Review
from src.models.run import Run
from src.services.runs import get_run
from src.utils.time import utc_stamp


def deployment_info(record, duplicate=False, package=None):
    info = {
        'id': record.id, 'run_id': record.run_id, 'device_id': record.device_id,
        'capacity_bytes': record.capacity_bytes, 'package_digest': record.package_digest,
        'status': record.status, 'detail': record.detail, 'duplicate': duplicate,
        'created_at': record.created_at,
    }
    if package is not None:
        info['package'] = {'digest': package.digest, 'size_bytes': package.size_bytes,
                           'groups': package.content['groups'], 'verification': package.content['verification']}
    return info


def request_hash(run_id, payload):
    key = {'run_id': run_id, 'device_id': payload.device_id, 'capacity_bytes': payload.capacity_bytes,
           'simulate_swap_failure': payload.simulate_swap_failure}
    return hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


def approved_run(session, run_id):
    run = session.get(Run, run_id)
    if run is None:
        raise LookupError('找不到运行')
    review = session.get(Review, run_id)
    if run.status != RunStatus.COMPLETED or review is None or review.decision != Decision.APPROVED:
        raise HTTPException(409, '仅复核批准的运行才能下发离线选模包')
    return run


def deploy(session, run_id, payload, actor):
    run = approved_run(session, run_id)
    digest_key = request_hash(run_id, payload)
    existing = session.scalar(select(Deployment).where(Deployment.request_hash == digest_key))
    if existing is not None:
        # 重试不重复发包：相同请求直接返回首次结果，不再触碰设备与包库
        package = session.get(OfflinePackage, existing.package_digest) if existing.package_digest else None
        return deployment_info(existing, duplicate=True, package=package)
    dataset = session.get(Dataset, run.dataset_id)
    rows, config, data, trial, trials = fit_model(dataset.rows, run.settings)
    spec = model_spec(rows, config, trial)
    package, selection = select_package(spec)
    now = utc_stamp()
    if package is None:
        record = Deployment(request_hash=digest_key, run_id=run.id, device_id=payload.device_id,
                            capacity_bytes=payload.capacity_bytes, package_digest=None,
                            status=DeploymentStatus.NO_QUALIFIED_PACKAGE,
                            detail='无合格选模包（候选均溢出或归组不一致），设备保留旧版。'
                                   f"候选核算：{selection['candidates']} 个，溢出 {selection['overflow']} 个，"
                                   f"归组不一致 {selection['inconsistent']} 个。",
                            created_at=now)
        session.add(record)
        session.commit()
        return deployment_info(record)
    stored = session.get(OfflinePackage, package.digest)
    if stored is None:
        stored = OfflinePackage(digest=package.digest, run_id=run.id, size_bytes=len(package.blob),
                                content=package.content, blob=package.blob, created_at=now)
        session.add(stored)
        session.flush()
    if stored.size_bytes > payload.capacity_bytes:
        record = Deployment(request_hash=digest_key, run_id=run.id, device_id=payload.device_id,
                            capacity_bytes=payload.capacity_bytes, package_digest=stored.digest,
                            status=DeploymentStatus.REJECTED_CAPACITY,
                            detail=f'选模包 {stored.size_bytes} 字节超过设备容量 '
                                   f'{payload.capacity_bytes} 字节，拒绝下发，设备保留旧版。',
                            created_at=now)
        session.add(record)
        session.commit()
        return deployment_info(record, package=stored)
    device = session.get(DeviceState, payload.device_id)
    if device is None:
        device = DeviceState(device_id=payload.device_id, active_digest=None, active_run_id=None,
                             updated_at=now)
        session.add(device)
        session.flush()
    if device.active_digest == stored.digest:
        record = Deployment(request_hash=digest_key, run_id=run.id, device_id=payload.device_id,
                            capacity_bytes=payload.capacity_bytes, package_digest=stored.digest,
                            status=DeploymentStatus.ALREADY_ACTIVE,
                            detail='设备已在运行该选模包，未重复发包。', created_at=now)
        session.add(record)
        session.commit()
        return deployment_info(record, package=stored)
    if payload.simulate_swap_failure:
        record = Deployment(request_hash=digest_key, run_id=run.id, device_id=payload.device_id,
                            capacity_bytes=payload.capacity_bytes, package_digest=stored.digest,
                            status=DeploymentStatus.SWAP_FAILED,
                            detail='换包失败（演练），设备保留旧版选模包。', created_at=now)
        session.add(record)
        session.commit()
        return deployment_info(record, package=stored)
    device.active_digest = stored.digest
    device.active_run_id = run.id
    device.updated_at = now
    record = Deployment(request_hash=digest_key, run_id=run.id, device_id=payload.device_id,
                        capacity_bytes=payload.capacity_bytes, package_digest=stored.digest,
                        status=DeploymentStatus.DEPLOYED,
                        detail=f'已下发 {stored.size_bytes} 字节选模包并切换到组号 '
                               f'{"、".join(stored.content["groups"])}。', created_at=now)
    session.add(record)
    session.commit()
    return deployment_info(record, package=stored)


def list_deployments(session, run_id, actor):
    get_run(session, run_id, actor)
    records = session.scalars(select(Deployment).where(Deployment.run_id == run_id)
                              .order_by(Deployment.id.desc()).limit(100))
    return [deployment_info(record) for record in records]


def device_info(device):
    return {'device_id': device.device_id, 'active_digest': device.active_digest,
            'active_run_id': device.active_run_id, 'updated_at': device.updated_at}


def list_devices(session, actor):
    return [device_info(device) for device in
            session.scalars(select(DeviceState).order_by(DeviceState.device_id).limit(200))]


def get_device(session, device_id, actor):
    device = session.get(DeviceState, device_id)
    if device is None:
        raise LookupError('找不到设备')
    return device


def get_package(session, digest, actor):
    package = session.get(OfflinePackage, digest)
    if package is None:
        raise LookupError('找不到选模包')
    return package


def assign_on_device(session, device_id, payload, actor):
    device = get_device(session, device_id, actor)
    if device.active_digest is None:
        raise HTTPException(409, '设备还没有在用选模包，请先下发')
    package = get_package(session, device.active_digest, actor)
    row = {}
    for key, (label, minimum, maximum) in DIMENSIONS.items():
        try:
            row[key] = number_cell(getattr(payload, key), minimum, maximum)
        except ValueError as error:
            raise ValueError(f'{label}：{error}') from None
    for key, label in CATEGORIES.items():
        try:
            row[key] = text_cell(getattr(payload, key), 40)
        except ValueError as error:
            raise ValueError(f'{label}：{error}') from None
    group, distances = machine_assign(package.content, row)
    return {'device_id': device.device_id, 'package_digest': package.digest,
            'group': group, 'distances': distances}

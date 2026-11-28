from fastapi import APIRouter, Response

from src.controllers.dependencies import Actor, Db, Writer
from src.schemas.deployments import AssignCreate, DeployCreate
from src.services import deployments

router = APIRouter()


@router.post('/runs/{run_id}/deployments', status_code=201)
def deploy(run_id: int, payload: DeployCreate, session: Db, actor: Writer, response: Response):
    result = deployments.deploy(session, run_id, payload, actor)
    if result['duplicate']:
        response.status_code = 200
    return result


@router.get('/runs/{run_id}/deployments')
def list_run_deployments(run_id: int, session: Db, actor: Actor):
    return deployments.list_deployments(session, run_id, actor)


@router.get('/devices')
def list_devices(session: Db, actor: Actor):
    return deployments.list_devices(session, actor)


@router.get('/devices/{device_id}')
def device_detail(device_id: str, session: Db, actor: Actor):
    return deployments.device_info(deployments.get_device(session, device_id, actor))


@router.post('/devices/{device_id}/assign')
def assign(device_id: str, payload: AssignCreate, session: Db, actor: Actor):
    return deployments.assign_on_device(session, device_id, payload, actor)


@router.get('/packages/{digest}')
def package_detail(digest: str, session: Db, actor: Actor):
    package = deployments.get_package(session, digest, actor)
    return {'digest': package.digest, 'run_id': package.run_id, 'size_bytes': package.size_bytes,
            'created_at': package.created_at, 'content': package.content}


@router.get('/packages/{digest}/blob')
def package_blob(digest: str, session: Db, actor: Actor):
    package = deployments.get_package(session, digest, actor)
    return Response(package.blob, media_type='application/octet-stream',
                    headers={'Content-Disposition': f'attachment; filename="package-{digest[:12]}.bin"'})

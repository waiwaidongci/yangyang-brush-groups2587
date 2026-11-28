"""离线选模包的端到端校验：量化一致性、int32 溢出、下发、容量、换包与重试口径。"""
import pytest
from fastapi.testclient import TestClient

from src.main import app

PASSWORD = 'Demo-2611!'


@pytest.fixture(scope='module')
def client():
    with TestClient(app) as test_client:
        yield test_client


def login(client, email):
    response = client.post('/api/auth/login', json={'email': email, 'password': PASSWORD})
    assert response.status_code == 200, response.text
    return {'Authorization': f"Bearer {response.json()['access_token']}"}


@pytest.fixture(scope='module')
def analyst(client):
    return login(client, 'analyst@demo.local')


@pytest.fixture(scope='module')
def admin(client):
    return login(client, 'admin@demo.local')


@pytest.fixture(scope='module')
def viewer(client):
    return login(client, 'viewer@demo.local')


def create_run(client, headers, label, settings=None):
    response = client.post('/api/runs', headers=headers,
                           json={'label': label, 'dataset_id': 1, 'settings': settings or {}})
    assert response.status_code == 201, response.text
    return response.json()['id']


def approve(client, headers, run_id):
    response = client.post(f'/api/runs/{run_id}/review', headers=headers,
                           json={'decision': 'approved', 'note': '复核通过'})
    assert response.status_code == 201, response.text


@pytest.fixture(scope='module')
def approved_run(client, analyst, admin):
    run_id = create_run(client, analyst, '离线包测试初排')
    approve(client, admin, run_id)
    return run_id


def test_unapproved_run_cannot_deploy(client, analyst):
    run_id = create_run(client, analyst, '未获批运行')
    response = client.post(f'/api/runs/{run_id}/deployments', headers=analyst,
                           json={'device_id': 'tuft-1', 'capacity_bytes': 1024})
    assert response.status_code == 409


def test_deploy_and_idempotent_retry(client, analyst, approved_run):
    payload = {'device_id': 'tuft-1', 'capacity_bytes': 1024}
    first = client.post(f'/api/runs/{approved_run}/deployments', headers=analyst, json=payload)
    assert first.status_code == 201, first.text
    body = first.json()
    assert body['status'] == 'deployed'
    assert body['duplicate'] is False
    assert body['package']['size_bytes'] > 0
    assert body['package']['verification']['consistent'] is True
    assert body['package']['verification']['worst_case'] <= body['package']['verification']['int32_max']
    # 重试不重复发包：相同请求返回首次结果，不产生新记录
    retry = client.post(f'/api/runs/{approved_run}/deployments', headers=analyst, json=payload)
    assert retry.status_code == 200
    assert retry.json()['duplicate'] is True
    assert retry.json()['id'] == body['id']
    assert retry.json()['status'] == 'deployed'
    records = client.get(f'/api/runs/{approved_run}/deployments', headers=analyst).json()
    assert len(records) == 1
    device = client.get('/api/devices/tuft-1', headers=analyst).json()
    assert device['active_digest'] == body['package_digest']
    assert device['active_run_id'] == approved_run


def test_same_package_not_resent(client, analyst, approved_run):
    # 同一模型发往第二台设备 → 正常下发；再以不同容量评估首台设备 → 已在用，不重复发包
    other = client.post(f'/api/runs/{approved_run}/deployments', headers=analyst,
                        json={'device_id': 'tuft-2', 'capacity_bytes': 1024})
    assert other.status_code == 201
    assert other.json()['status'] == 'deployed'
    again = client.post(f'/api/runs/{approved_run}/deployments', headers=analyst,
                        json={'device_id': 'tuft-1', 'capacity_bytes': 512})
    assert again.status_code == 201
    assert again.json()['status'] == 'already_active'
    assert again.json()['duplicate'] is False


def test_capacity_rejection_keeps_old_version(client, analyst, admin, approved_run):
    # 第二套模型（权重不同 → 包不同）容量不足 → 拒绝下发，设备保留旧版
    run_id = create_run(client, analyst, '离线包权重复算', {'category_weight': 0.1})
    approve(client, admin, run_id)
    before = client.get('/api/devices/tuft-1', headers=analyst).json()
    response = client.post(f'/api/runs/{run_id}/deployments', headers=analyst,
                           json={'device_id': 'tuft-1', 'capacity_bytes': 64})
    assert response.status_code == 201
    assert response.json()['status'] == 'rejected_capacity'
    assert response.json()['package']['size_bytes'] > 64
    after = client.get('/api/devices/tuft-1', headers=analyst).json()
    assert after['active_digest'] == before['active_digest']
    assert after['active_run_id'] == before['active_run_id']


def test_swap_failure_keeps_old_version(client, analyst, admin, approved_run):
    run_id = create_run(client, analyst, '离线包换包演练', {'groups': 3})
    approve(client, admin, run_id)
    before = client.get('/api/devices/tuft-1', headers=analyst).json()
    payload = {'device_id': 'tuft-1', 'capacity_bytes': 1024, 'simulate_swap_failure': True}
    response = client.post(f'/api/runs/{run_id}/deployments', headers=analyst, json=payload)
    assert response.status_code == 201
    assert response.json()['status'] == 'swap_failed'
    after = client.get('/api/devices/tuft-1', headers=analyst).json()
    assert after['active_digest'] == before['active_digest']
    # 重试不重复发包：相同的失败请求重试仍返回首次失败结果，不再次尝试换包
    retry = client.post(f'/api/runs/{run_id}/deployments', headers=analyst, json=payload)
    assert retry.status_code == 200
    assert retry.json()['duplicate'] is True
    assert retry.json()['status'] == 'swap_failed'
    assert client.get('/api/devices/tuft-1', headers=analyst).json()['active_digest'] == before['active_digest']


def test_offline_assign_matches_report(client, analyst, approved_run):
    # 断网机台按获批模型给新刷束选模：与运行报告的分组一致
    report = client.get(f'/api/runs/{approved_run}', headers=analyst).json()
    members = next(table for table in report['result']['tables'] if table['key'] == 'members')
    columns = members['columns']
    samples = {}
    for row in members['rows'][:12]:
        samples[row['id']] = row
    for row in samples.values():
        payload = {'bristle_length_mm': row['bristle_length_mm'], 'bundle_diameter_mm': row['bundle_diameter_mm'],
                   'bristle_count': row['bristle_count'], 'material': row['material'],
                   'process_use': row['process_use']}
        response = client.post('/api/devices/tuft-1/assign', headers=analyst, json=payload)
        assert response.status_code == 200, response.text
        assert response.json()['group'] == row['group']
        distances = response.json()['distances']
        assert min(distances, key=distances.get) == response.json()['group']


def test_assign_rejects_unknown_label_and_bad_numbers(client, analyst):
    payload = {'bristle_length_mm': 25.4, 'bundle_diameter_mm': 3.14, 'bristle_count': 128,
               'material': '未知毛料', 'process_use': '细槽清扫'}
    response = client.post('/api/devices/tuft-1/assign', headers=analyst, json=payload)
    assert response.status_code == 422
    payload['material'] = '棕榈纤维'
    payload['bristle_length_mm'] = 500
    response = client.post('/api/devices/tuft-1/assign', headers=analyst, json=payload)
    assert response.status_code == 422


def test_assign_without_package_conflicts(client, analyst):
    payload = {'bristle_length_mm': 25.4, 'bundle_diameter_mm': 3.14, 'bristle_count': 128,
               'material': '棕榈纤维', 'process_use': '细槽清扫'}
    response = client.post('/api/devices/tuft-none/assign', headers=analyst, json=payload)
    assert response.status_code == 404


def test_package_inspection_and_blob(client, analyst, approved_run):
    records = client.get(f'/api/runs/{approved_run}/deployments', headers=analyst).json()
    digest = records[0]['package_digest']
    detail = client.get(f'/api/packages/{digest}', headers=analyst).json()
    assert detail['content']['digest'] == digest
    assert detail['content']['verification']['cases'] == 104 * 16
    blob = client.get(f'/api/packages/{digest}/blob', headers=analyst)
    assert blob.status_code == 200
    assert len(blob.content) == detail['size_bytes']


def test_swap_to_new_model(client, analyst, admin):
    # 正常换包：新模型下发后设备切换到新包，断网选模跟随新模型
    run_id = create_run(client, analyst, '离线包换模型', {'category_weight': 0.1})
    approve(client, admin, run_id)
    before = client.get('/api/devices/tuft-1', headers=analyst).json()
    response = client.post(f'/api/runs/{run_id}/deployments', headers=analyst,
                           json={'device_id': 'tuft-1', 'capacity_bytes': 1024})
    assert response.status_code == 201
    assert response.json()['status'] == 'deployed'
    after = client.get('/api/devices/tuft-1', headers=analyst).json()
    assert after['active_digest'] != before['active_digest']
    assert after['active_run_id'] == run_id
    report = client.get(f'/api/runs/{run_id}', headers=analyst).json()
    members = next(table for table in report['result']['tables'] if table['key'] == 'members')
    row = members['rows'][0]
    payload = {key: row[key] for key in
               ('bristle_length_mm', 'bundle_diameter_mm', 'bristle_count', 'material', 'process_use')}
    answer = client.post('/api/devices/tuft-1/assign', headers=analyst, json=payload)
    assert answer.json()['group'] == row['group']


def test_exact_capacity_is_accepted(client, analyst, approved_run):
    records = client.get(f'/api/runs/{approved_run}/deployments', headers=analyst).json()
    size = next(r for r in records if r['package_digest'])['package_digest']
    package = client.get(f'/api/packages/{size}', headers=analyst).json()
    response = client.post(f'/api/runs/{approved_run}/deployments', headers=analyst,
                           json={'device_id': 'tuft-8', 'capacity_bytes': package['size_bytes']})
    assert response.status_code == 201
    assert response.json()['status'] == 'deployed'
    too_small = client.post(f'/api/runs/{approved_run}/deployments', headers=analyst,
                            json={'device_id': 'tuft-9', 'capacity_bytes': package['size_bytes'] - 1})
    assert too_small.json()['status'] == 'rejected_capacity'


def test_viewer_readonly(client, viewer, approved_run):
    response = client.post(f'/api/runs/{approved_run}/deployments', headers=viewer,
                           json={'device_id': 'tuft-3', 'capacity_bytes': 1024})
    assert response.status_code == 403
    assert client.get('/api/devices', headers=viewer).status_code == 200
    assert client.get(f'/api/runs/{approved_run}/deployments', headers=viewer).status_code == 200

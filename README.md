# 棕刷束规格换模分组

小型传统机器学习后端。K-prototypes 混合数值与类别的分群。提供台账校验与导入、参数校验与同步计算、结果复核和 CSV 导出。完整业务口径见 [BUSINESS.md](BUSINESS.md)。

## 本地运行

```sh
docker compose up -d --build --wait
curl -fsS http://127.0.0.1:19346/api/health
curl -fsS http://127.0.0.1:19346/api/spec
```

API 默认监听 `127.0.0.1:19346`。接口文档在 `/api/docs`，机器可读规范在 `/api/openapi.json`。数据保存在 SQLite 具名卷中，`docker compose down` 后仍可使用。服务首次启动会装载模拟业务数据。

| 本地演示账号 | 口令 | 权限 |
|---|---|---|
| `analyst@demo.local` | `Demo-2611!` | 导入数据、运行计算、核对结果 |
| `admin@demo.local` | `Demo-2611!` | 分析员权限及结果复核 |
| `viewer@demo.local` | `Demo-2611!` | 查阅来源、已批准的结果并导出 CSV |

## API 工作流

1. `POST /api/auth/login` 接收带 `email`、`password` 的 JSON。后续业务请求通过 `Authorization: Bearer <access_token>` 鉴权。
2. `GET /api/spec` 查看 CSV 列、参数和结果口径。`GET /api/datasets` 查找演示台账，或用 `POST /api/datasets` 提交带 `name`、`csv` 的 JSON。
3. `POST /api/runs` 提交 `dataset_id`、`label` 和可选的 `settings`。响应包含运行 ID 及最终状态。`GET /api/runs/{id}` 返回业务指标、表格或失败原因。
4. 负责人调用 `POST /api/runs/{id}/review`，提交 `decision`（`approved` 或 `rejected`）和 `note`。批准后可通过 `GET /api/runs/{id}/export/{table_key}` 下载业务表。表名和字段从运行结果取得。
5. 批准后可用 `POST /api/runs/{id}/deployments` 把模型压成整数选模包下发植毛机，提交 `device_id`、`capacity_bytes`（可选 `simulate_swap_failure` 演练换包失败）。相同请求重试不重复发包。`GET /api/runs/{id}/deployments` 查看下发记录，`GET /api/devices/{device_id}` 查看设备在用包。
6. `GET /api/packages/{digest}` 查看选模包内容，`GET /api/packages/{digest}/blob` 下载二进制包体。`POST /api/devices/{device_id}/assign` 模拟断网机台用在用包给新刷束归组，提交五个台账字段，返回组号与各组整数距离。

## 代码与配置

- `backend/src/domain` 实现数据规范、模拟样本、业务算法与离线整数选模包。
- `backend/src/services` 与 `backend/src/models` 实现台账、计算、用户权限、复核记录与选模包下发。
- `backend/src/routes`、`schemas` 和 `controllers` 提供 FastAPI 接口与输入输出约束。
- `backend/migrations` 和 `backend/scripts` 提供 SQLite 初始化和可重复执行的演示数据装载。
- `backend/tests` 提供离线选模包的领域校验与接口校验：`python3 -m pytest tests/`。

可在 `.env` 中配置 `BACKEND_PORT`、`SEED_DEMO` 和 `JWT_SECRET`。演示账号、默认签名密钥及模拟台账用于本地验证。启用演示数据也可执行 `docker compose exec -T backend python -m scripts.seed_demo`。

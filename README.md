# 盐径青砖·窑温巡查账本并行补录

基础设施 / 数据库 · MySQL Binlog 逻辑时钟与并行应用排程 · 小型纯后端服务

盐径青砖的 8 人烧制班每天用窑温巡检账本确认烧制曲线。副本维护后，值班员收到一段 mysqlbinlog 事务序号和巡查账目，需判断能否在签班前补齐。人工相加忽略并行收益、重复写同一窑号有顺序冲突，保序提交又会让较短事务提前结束后仍占用工位。签班员按回执选择可用工位数，或为下一班保留更长补录窗口。

## 模块

1. 窑温补录日志清单
2. 逻辑时钟与账目依赖
3. 并行工位提交回放
4. 签班补录窗口核定
5. 副本回报签班核验

## 核心机制

取 last_committed 前缀和每个窑号最近一次写入作为依赖，按事务顺序分派到有限工位，用最小堆推进应用完成时间。保序模式下已应用事务直到连续提交才释放工位。比较单工位、配置工位以及取消工位和分派顺序限制后的依赖临界路径；用 MySQL JSON_TABLE 独立读回日志计数和耗时。

签班核验按补录单对账副本回报的开工与提交时刻：漏报或串单（重复、超出原排程）即拒签。每个工位的报时相对回放起点共用一个声明区间内的时钟偏差，提交依赖、工位占用（开工占到提交）与交班时限须在所有可能偏差下成立，按最不利偏差角点判定。同一补录单的两份回报可并发核验，回执表主键保证只签一份；以 `order_no + report_no` 幂等，中断重试回读原结果，不新增回执。

固定一份 binlog 连续区间，从已应用水位开始，耗时由导入清单提供。模型以提交事件释放依赖，覆盖巡检账户写冲突和保序等待；不连接实际副本或更改复制配置。

## 启动

```bash
cp .env.example .env
docker compose up --build -d --wait
docker compose exec -T backend python -m scripts.seed_demo
```

API 网关 `http://127.0.0.1:18275`。直接后端端口为 `19275`，数据库端口为 `17775`。
查看 `/health`、`/api/profile` 和 `/openapi.json`。各端口默认仅监听本地回环地址。

| 服务 | 职责 |
|---|---|
| gateway | NGINX API 反向代理 |
| backend | Python 3.11、FastAPI、Pydantic、SQLAlchemy |
| worker | SQL 持久队列、业务执行和运行证据 |
| db | MySQL 8.0 / 输入、任务、证据和审计 |
| redis | Worker 心跳与依赖健康 |

## 演示权限

三个账户共用本地演示密码 `Xuzhe-lab-2026`。关闭 `SEED_DEMO` 后启动时跳过演示种子。
如需接入其他客户端，使用实际配置覆盖示例签名密钥及数据库口令。

| 账户 | 能力 |
|---|---|
| `viewer@demo.local` | 读取输入、任务和下载已完成证据 |
| `operator@demo.local` | 读取并提交输入和执行任务 |
| `admin@demo.local` | 以上权限及读取审计记录 |

## 业务交班剧本

1. 访问 `http://127.0.0.1:18275/health`，确认数据库与 worker 就绪。
2. POST `/api/auth/login` 取得操作员 JWT。随后的鉴权请求使用 `Authorization: Bearer <access_token>`。
3. GET `/api/batches` 获取交班样本 ID，再 GET `/api/batches/{id}` 读取输入和校验和。
4. POST `/api/batches` 保存这次交班快照，请求示例如下。
5. POST `/api/runs` 携带 `{"input_id":"<新批次 ID>"}` 创建后台执行。
6. GET `/api/runs/{id}` 直到状态为 `succeeded`。用 KILN-SHIFT-1129 复演窑温账本，比较串行 165 ms 和三 worker 的 100 ms 并交接阻塞依赖。
7. GET `/api/runs/{id}/export` 下载 JSON。管理员可以从 `/api/audit` 查到创建、排队和完成记录。
8. POST `/api/signoffs` 提交某补录单下一份副本回报并立即核验，请求示例如下。`signed` 为真时返回 `receipt_no` 回执；否则 `reasons` 给出未签原因（漏报 `missing_report`、串单 `crossed_order`、提交依赖 `dependency`、工位占用 `occupancy`、交班时限 `deadline`、并发已签 `already_signed`）。相同 `order_no + report_no` 重试返回原结果（HTTP 200），内容不同的同键提交返回 409。
9. GET `/api/signoffs/{order_no}` 按补录单回读签成的回报（含回执与回报原文）和其余各份的未签原因。

```json
{
  "order_no": "SHIFT-1129-A",
  "report_no": "REPLICA-1",
  "input_id": "<批次 ID>",
  "report": {
    "clock_skew_ms": {
      "W1": {"min_ms": -3, "max_ms": 3},
      "W2": {"min_ms": -2, "max_ms": 4},
      "W3": {"min_ms": 0, "max_ms": 5}
    },
    "entries": [
      {"sequence_number": 101, "workstation": "W1", "start_ms": 0, "submit_ms": 55},
      {"sequence_number": 102, "workstation": "W2", "start_ms": 0, "submit_ms": 10},
      {"sequence_number": 103, "workstation": "W3", "start_ms": 0, "submit_ms": 30},
      {"sequence_number": 104, "workstation": "W1", "start_ms": 55, "submit_ms": 95},
      {"sequence_number": 105, "workstation": "W2", "start_ms": 62, "submit_ms": 87},
      {"sequence_number": 106, "workstation": "W1", "start_ms": 101, "submit_ms": 106}
    ]
  }
}
```

```json
{
  "label": "交班验证",
  "data": {
    "replay_ticket": "KILN-SHIFT-1129",
    "baseline_sequence": 100,
    "workers": 3,
    "preserve_commit_order": true,
    "window_ms": 110,
    "transactions": [
      {
        "sequence_number": 101,
        "last_committed": 100,
        "apply_ms": 55,
        "kiln_accounts": [
          "KILN-5"
        ]
      },
      {
        "sequence_number": 102,
        "last_committed": 100,
        "apply_ms": 10,
        "kiln_accounts": [
          "KILN-7"
        ]
      },
      {
        "sequence_number": 103,
        "last_committed": 100,
        "apply_ms": 30,
        "kiln_accounts": [
          "KILN-9"
        ]
      },
      {
        "sequence_number": 104,
        "last_committed": 100,
        "apply_ms": 40,
        "kiln_accounts": [
          "KILN-7"
        ]
      },
      {
        "sequence_number": 105,
        "last_committed": 103,
        "apply_ms": 25,
        "kiln_accounts": [
          "KILN-5",
          "KILN-9"
        ]
      },
      {
        "sequence_number": 106,
        "last_committed": 104,
        "apply_ms": 5,
        "kiln_accounts": [
          "KILN-7"
        ]
      }
    ]
  }
}
```

## 目录与配置

- `backend/src/domain/` 包含业务规格、输入、样本和机制实现。
- `backend/src/routes/`、`services/`、`repositories/` 对应接口、执行和存取。
- `backend/src/models.py` 定义用户、批次、任务、运行证据与审计表。
- `backend/src/constants.py` 和 OpenAPI 定义角色与运行状态。任务状态依次为 queued、running、succeeded 或 failed。
- `.env.example` 包含回环端口、数据库驱动、Redis 地址、JWT 与 seed 配置。
- 开发时可以用 `docker compose up -d --build backend worker` 单独迭代 Python 服务。BI 或其他下游可读取导出的 JSON。
- 停止并清除本次演示数据使用 `docker compose down -v --remove-orphans`。

## 许可证

本批项目使用 MIT License，见 LICENSE。

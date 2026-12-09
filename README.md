# S2-CRM-039 合同重复识别 / 草稿合同合并 / 已签疑似重复报告

FastAPI + SQLAlchemy 2 + PostgreSQL 16 的最小可运行实现。四规则判重、草稿合同合并（连带会员与回款期次）、只读疑似重复报告。

## 目录

| 路径 | 作用 |
| --- | --- |
| `crm/dedup/contract.py` | 四条判重规则，纯函数、整数运算 |
| `crm/dedup/service.py` | 合并服务（先校验后写）、单条重复查询、报告 |
| `crm/api/contracts_dedup.py` | 4 个 HTTP 接口 |
| `crm/models.py` | contracts / memberships / receivables |
| `crm/iam.py` | IAM 依赖桩，提供 `crm.contract.merge` 权限校验 |
| `crm/stubs.py` | `record_change` 审计桩（接口签名固定） |
| `tests/` | pytest，真库 PG16，每个用例独立 schema 且整体回滚 |

## 判重规则表

| 规则 | 命中条件 | 分值 | 说明 |
| --- | --- | --- | --- |
| R1 | `esign_flow_id` 非空且相同 | 100 | 电子签流程唯一，跨企业与期限一律命中 |
| R2 | `contract_no` 去连字符、去首尾空格、转大写后相同 | 95 | 例：`HT-2026-001` ≡ `ht2026001` |
| R3 | 同企业 + 期限重叠 + `amount_fen` 完全相等 | 90 | 期限为闭区间，端点相接算重叠；任一端缺日期不算重叠 |
| R4 | 同企业 + 期限重叠 + `abs(a-b)*100 <= max(a,b)` | 70 | 纯整数比较，按需求原文的「差额 × 100 ≤ 较大金额」 |

取分值最高者；同分按 R1 > R2 > R3 > R4 取说明。R1/R2 命中后不再评估 R3/R4（同一签章流上的等额合同不应被降格成 90）。

### R4 的口径

R4 按需求原文逐字实现：`|a-b| * 100 <= max(a, b)`，只有整数乘法和比较，没有除法也没有浮点。边界是闭的，因此：

| 甲（分） | 乙（分） | 差额 × 100 | 较大金额 | 结论 |
| --- | --- | --- | --- | --- |
| 10000 | 10100 | 10000 | 10100 | 命中 70 |
| 10000 | 10101 | 10100 | 10101 | 命中 70（原文规则允许，见下） |
| 10000 | 9900 | 10000 | 10000 | 命中 70 |
| 10000 | 75000 | 6500000 | 75000 | 不命中 |
| 12000000 | 12120000 | 12000000 | 12120000 | 命中 70 |
| 12000000 | 12130000 | 13000000 | 12130000 | 不命中 |

说明：在这条公式下宽松分（70）只在两条独立金额线索（`contract_no` 与 `esign_flow_id`）都未命中时才会生效，且它只是把合同标成「疑似重复」并给 70 分，真正合并必须由人工带 `confirm=true` 调接口、且被合并方必须是 draft；因此边界处的宽松是可接受的。
全程不出现浮点除法，金额放大到亿级也不会因精度漂移改变结论；`tests/crm/test_dedup.py` 里有一条用例把 `float()` 替换成抛异常的函数，证明实现从不走浮点。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/crm/contracts/duplicate-check` | 建单前预检：用未落库的合同参数与存量合同比对 |
| GET | `/api/crm/contracts/{id}/duplicates` | 指定合同的疑似重复清单（分值 > 0，按分值降序） |
| POST | `/api/crm/contracts/merge` | 合并草稿合同，需 `crm.contract.merge` 权限 |
| GET | `/api/crm/contracts/duplicates/report` | 只读报告：双方均 `active` 且未软删、分值 ≥ 90 的合同对，每对只出现一次 |

字面量路径 `/duplicates/report` 声明在 `/{contract_id}/duplicates` 之前，路由不会串。

## 合并语义

请求：`{"master_id": uuid, "duplicate_ids": [1~3 个 uuid], "confirm": true}`。

校验（全部通过才写库，任何一条不满足则整笔不落库）：

1. `confirm` 必须为 `true`，否则 422 `CRM_MERGE_CONFIRM_REQUIRED`；
2. `duplicate_ids` 1–3 个、互不重复、不能包含 `master_id`，否则 422 `CRM_MERGE_INVALID_REQUEST`；
3. 主记录与被合并记录都必须是 `status=draft` 且 `esign_status ∈ {not_started, rejected, expired, revoked}`，否则 409 `CRM_MERGE_CONTRACT_SIGNED`（已签 `signed` 或 `completed` 一律拒绝），并带回违规记录的 `contract_id / status / esign_status`；
4. 被合并合同的任一回款期次已收款（`received_fen > 0`）则 409 `CRM_MERGE_RECEIVABLE_PAID`。

写入（单事务）：

1. 被合并合同的会员关系 `contract_id` 改写为主记录；
2. 主记录无回款期次时，被合并合同的期次**整体迁入**主记录，`seq / amount_fen / due_date` 原样保留；主记录已存在期次时，被合并合同的期次软删除并打 `retired_by_merge=true`；
3. 被合并合同写 `merged_into_id` 并软删除（`deleted_at`）；
4. 调用一次 `record_change(action="merge")`。

## 运行

```bash
pip install fastapi sqlalchemy psycopg[binary] pytest httpx
$env:DSH_CRM_DATABASE_URL = "<postgresql+psycopg 连接串>"   # 例：用户、口令、主机、端口、库名按实际环境填写
$env:DSH_CRM_TEST_DATABASE_URL = "<postgresql+psycopg 连接串，专用测试库>"
$env:PYTHONPATH = "."
python -m pytest tests -q
uvicorn crm.main:app --port 8000
```

DSN 只从环境变量读取，仓库里不落任何连接串。未设置 `DSH_CRM_TEST_DATABASE_URL` 时 DB 相关用例 `skip`，纯规则用例照常运行。

## 与外部工单的衔接

- `crm/iam.py`：S2-IAM 上线后把 `get_principal` 换成真实实现即可，接口另有 `app.dependency_overrides` 供集成测试覆盖；
- `crm/stubs.py`：S2-AUDIT 上线后把 `crm.stubs.record_change` 替换成 `crm.audit.record_change`，调用签名已固定。
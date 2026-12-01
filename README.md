# Shuttle SMS Drafting Service

机场接驳车临时改点通知的英文短信配稿服务。调度员提交一份带占位符的模板、
附句备选短句和各旅客组的实际值，服务为所有组选出**共用的一套写法**（改写的
附句处数最少），按 GSM-7 / UTF-16 规则计段，并在取待发清单时统一校验段数上限。

## 功能与规则

- **模板**：必须包含 `{shift}`（班次）、`{meeting_point}`（集合点）、
  `{departure_time}`（发车时刻）三个占位符；可声明最多 **8 处附句槽位**
  （如 `{arrival_note}`），每处附句给出 1 个默认句和 1–3 个短句备选
  （备选可为空串，表示整句省略）。
- **试稿**（`POST /trials`）：录入模板、槽位、统一段数上限（**1 或 2**）和各组
  实际值。服务代入实值计段，在“全部组都不超限”的前提下选出**改写附句处数最少**
  的写法（同处数时按槽位顺序、备选顺序取先出现者）。找不到合用的写法返回
  `422 no_solution`。
- **计段**：
  - 全文均为 GSM-7 字符（3GPP TS 23.038 默认字母表）时按 GSM-7 计：
    基本字符 1 单位，扩展字符（`^ { } \ [ ] ~ | €` 和换页符）**2 单位**；
  - 只要出现一个非 GSM-7 字符，**整条按 UTF-16 码元计**（BMP 字符 1 单位，
    代理对字符 2 单位）；
  - 容量：单段 160 / 70，拼接每段 153 / 67（GSM-7 / UCS-2）；
  - 分段采用贪心装填，**不拆开扩展字符或代理对**——边界处的双单位字符整体
    移入下一段（本段浪费 1 单位）。
- **补录**（`POST /trials/{id}/groups`）：试稿后可补录旅客组，返回各组按试稿
  写法算出的正文、段数和 `within_limit` 标记。
- **坏字符拒收**：模板、附句默认句/备选（即使该备选不会被选中）、组号及占位符
  实值中只要出现**孤立的 UTF-16 代理码元**（U+D800–U+DFFF，无法编码为合法
  UTF-8/JSON），新建试稿与补录一律返回 **422 `invalid_text`**，响应体为可解析
  JSON，用 `fields[].field` 指出出错字段路径、`fields[].code_points` 列出坏码点。
  新建被拒时**不会留下试稿**；补录整批拒收、名单不变，修正后可用原组号重交。
  合法 emoji（代理对）与字面反斜杠原样保留；请求体中未声明的顶层字段照常忽略。
- **待发清单**（`GET /trials/{id}/send-list`）：按试稿选定的写法生成**当前**各组
  的正文和段数；任一组超限则返回 `409 segment_limit_exceeded`，报出超限组号并
  **拒发整份清单**。

## 启动

```bash
docker compose up --build
# 打开 http://localhost:8000/docs
```

本地开发（Python 3.11+）：

```bash
pip install -r requirements.txt -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
```

## 在 /docs 中演示

`POST /trials` 的请求体已内置示例，点 *Try it out* 直接提交即可：

```json
{
  "template": "Shuttle update: {shift} now departs at {departure_time} from {meeting_point}. {arrival_note} {boarding_note}",
  "slots": [
    {
      "name": "arrival_note",
      "default": "Please gather at the new meeting point 15 minutes before departure.",
      "alternatives": ["Please gather 15 min early."]
    },
    {
      "name": "boarding_note",
      "default": "Show this message to the driver when boarding the shuttle.",
      "alternatives": ["Show this to the driver."]
    }
  ],
  "segment_limit": 2,
  "groups": [
    {"id": "G1", "values": {"shift": "Bus A / CA123", "meeting_point": "Terminal 2, Arrivals Door 4", "departure_time": "08:40"}},
    {"id": "G2", "values": {"shift": "Bus B / MU510", "meeting_point": "Terminal 1, Gate 7", "departure_time": "09:05"}}
  ]
}
```

实测结果（`scripts/demo_flow.py` 输出）：

| 步骤 | 结果 |
| --- | --- |
| 试稿 limit=2 | `rewrites=0`（默认句即可）；G1 = 211 单位 / 2 段，G2 = 202 / 2 段 |
| 试稿 limit=1 | `rewrites=2`（两处附句都改写）；G1 = 137 / 1 段，G2 = 128 / 1 段 |
| 补录 G3 | 203 单位 / 2 段，`within_limit=true` |
| 取待发清单 | 200，G1/G2/G3 三条正文及段数 |
| 补录 G9（集合点 400 字符） | 584 单位 / 4 段，`within_limit=false` |
| 再取待发清单 | **409**，`over_limit=[{"group_id":"G9","segments":4,"segment_limit":2}]`，整份拒发 |
| 不可解试稿（300 字符附句、limit=1） | **422** `no_solution` |

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/trials` | 试稿：解出共用写法并返回各组正文/段数；无解 422 |
| GET | `/trials/{trial_id}` | 查看试稿（写法 + 当前各组结果） |
| POST | `/trials/{trial_id}/groups` | 补录旅客组（组号重复 409） |
| GET | `/trials/{trial_id}/send-list` | 待发清单；任一组超限则 409 并拒发整份 |
| GET | `/health` | 健康检查 |
| GET | `/` | 重定向到 `/docs` |

错误响应统一为 `{"detail": ..., "code": ..., ...}`，`code` 取值：
`no_solution`、`segment_limit_exceeded`、`trial_not_found`、`group_exists`、
`invalid_template`、`invalid_slot`、`invalid_group`、`invalid_segment_limit`、
`too_many_slots`、`no_groups`、`invalid_text`。

`invalid_text` 的响应额外携带 `fields`，例如：

```json
{
  "detail": "text contains isolated UTF-16 surrogate code unit(s); fix the marked field(s) before resubmitting",
  "code": "invalid_text",
  "fields": [
    {"field": "groups[0].values.meeting_point", "code_points": ["U+D83D"]}
  ]
}
```

## 测试

```bash
# 核心逻辑（纯标准库，无需安装依赖）
python3 -m unittest discover -s tests -v

# 含 HTTP API 测试（需 fastapi/httpx，容器内已装）
docker compose exec app python -m unittest discover -s tests -v

# 业务流程演示（无需依赖）
python3 scripts/demo_flow.py
```

## 结构

```
app/
  sms.py       # GSM-7 / UTF-16 计段（纯标准库）
  core.py      # 模板校验、写法优化、试稿存储、待发清单（纯标准库）
  schemas.py   # pydantic 请求/响应模型（含 /docs 示例）
  main.py      # FastAPI 路由（薄适配层）
tests/
  test_core.py # 计段与业务逻辑单测（标准库 unittest）
  test_api.py  # HTTP API 测试（TestClient，缺 fastapi 时自动跳过）
scripts/
  demo_flow.py # 端到端业务流程演示
Dockerfile, docker-compose.yml, requirements*.txt
```

## 设计说明与已知限制

- **写法优化**：按“改写处数”从 0 开始递增枚举（每处槽位：默认句 + 最多 3 个
  备选），第一个让所有组都合格的组合即为答案；8 槽位 × 4 选项最坏 65536 种，
  对每组只做一次字符串代入和计段，开销可控。同处数时结果确定（槽位顺序、
  备选顺序取先者），未做“同处数下更短正文”之类的次级排序。
- **写法冻结**：试稿成功后写法即固定；补录组不参与重新求解，超限在取待发
  清单时报出并整份拒发（符合需求）。若需重新优化，请用新的组集合重新试稿。
- **存储**：试稿保存在内存中，服务重启即清空；多副本部署需自行替换为共享存储。
- **编码判定**：按整条消息判定 GSM-7 / UCS-2；GSM-7 采用 3GPP 默认字母表，
  未处理各国语言偏移表（national language shift tables）。
- 空消息按 1 段计；模板支持 `{{` / `}}` 转义字面花括号，不支持格式规格
  （`{x:>10}`）与转换符（`{x!r}`）。

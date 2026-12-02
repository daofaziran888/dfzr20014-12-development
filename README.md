# 物流承运商招标调度服务

货主发布运输需求，承运商参与竞标报价，系统根据报价时效和运力评分自动匹配中标方并生成调度指令，衔接电子运单和签收对账。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

## 评分核查（考核复核令）

承运商对履约得分提出异议时，由「考核复核令」承载评分核查权限，把准时率、完好率、受理范围三项指标交给**评分复核**与**考核审定**两个角色按考核周期、归属承运商只读核查。涉及三个新模块（`trust_auth` 受托授权、`appeal_evidence` 上诉佐证、`review_order` 考核复核令）及 `/api/review/*` 工作流接口：

- `POST /api/intake/trust_auth` 登记受托授权（归属承运商+授权周期+授权指标），`撤回代理` 动作撤权；
- `POST /api/review/trustee/evidence` 受托人提交佐证：仅授权周期、指标、归属同时命中才进入「待核查」，授权无效的佐证登记留痕但永不进入得分；
- `GET /api/review/orders/{id}/evidence?role=评分复核|考核审定` 按归属只读查看证据；受托人（`role=受托人&trustee=...`）只能看本归属本人证据，跨归属查阅被拒；
- `POST /api/review/orders/{id}/evidence/adopt|release` 采用/移出授权有效佐证；
- 复核终结二选一且互斥：`close-no-evidence`（无补件终结，禁止存在采用佐证）或 `recalculate`（重算送审，须至少一笔采用佐证），同一笔待核凭证不能既被无补件终结又计入新分数；
- `finalize/maintain` 或 `finalize/recalculate` 审定后给出「维持/重算」回执，把采用佐证关联到复核令与考核报告，重算回写新得分并保留报告原版可复查；撤权不改写历史审定得分；
- `GET /api/review/carriers/{承运商}/eligibility?period=...` 按最新审定得分核对承运商能否办理下一笔分配（整改资格）。

# guardfault

**你的 Agent 里有 20 个超时配置键。你验证过哪怕一个真的会开火吗？**

一个来自生产环境的真实故事：某科研对话 Agent 的首 token 超时闸在配置里"值守"了
数月——但模型网关把响应头和首个 SSE 帧放在同一个包里发送，这道闸每次量出来的时间
都约等于零。**它从未触发过。一次都没有。** 配置写着"在守"，现实是"脱岗"。

`guardfault` 让这类 bug 变得可测试，两条路：

1. **读数点故障注入**——在守卫**读取预算的那一刻**注入，而不是改配置，让 mock 出的
   超时与真实超时**行为逐字一致**（同样的异常类型、错误码、已出正文）。
2. **静态配置审计**——扫描超时配置里那些会藏"死闸"的形状：特殊状态值、类型混淆、
   错位键、跨环境漂移。

```
$ pip install guardfault            # 零依赖，Python 3.9+
$ guardfault audit ./configs/       # 找出可疑的超时旋钮
$ guardfault mock-llm --shape header-then-silent --first-token-delay 3
```

[English](README.md)

---

## 为什么"在读数点注入"？

直觉做法——把超时配置成 `0.001`——是个坑，而且是生产环境付过学费的坑：

| 会出什么事 | 你会得到什么 |
|---|---|
| `0` 在大多数守卫家族里是 **"这道闸关了"**，不是"立即超时" | 测试通过，但其实只是把守卫关了——假绿 |
| 运维夹取函数（`min(15, max(2, v))`）悄悄把 `0.001` 变成 `2.0` | 守卫 2 秒后才开火，测试的时序假设全错 |
| 守卫未配置（`None`），走的是内置常量 | 看不见的值没法注入 |
| 测试套件里散落着 `pytest.raises(Exception)` | mock 路径上的 `NameError` 会被当成"超时开火了" |

`guard_seconds` 在守卫读预算的位置调用，并强制执行四条规则——每一条背后都是一次
真实事故（见 [docs/methodology.md](docs/methodology.md)）：

- **R1——注入后的预算恒为正**（下限 `EPS_FLOOR`）。预算为 `0` 会打开大多数闸；
  零预算注入是最坏的那种假阴性。
- **R2——注入绝不复活关着的闸。** `0`（关闭）、`-1`（不限制）与缺席（内置默认值）
  一律拒绝注入并留原因。如果注入能把**关着的**闸变成会开火的闸，运维就会把
  "闸关着"误读成"超时逻辑已验证"。
- **R3——注入发生在所有夹取之后。** 把你的夹取函数传给
  `guard_seconds(clamp=...)`；注入的预算本身不再被夹取。夹取把值映到哨兵值上
  （`int(0.5) == 0`）会触发告警——这个形状曾悄悄关掉过真实的守卫。
- **R4——mock 必须像真的，靠构造保证。** `guard_seconds` 只改**时钟**，不改机制。
  你的代码照样通过 `asyncio.wait_for` 失败；
  `assert_fires_like_real_timeout` 证明 mock 失败与真实失败是同一种异常。

## 快速上手

用一次调用包住每个超时守卫：

```python
from guardfault import FaultController, RequestMark, guard_seconds

budget = guard_seconds(
    key="answer_s",              # 这个守卫读的配置键
    configured=config.answer_s,  # 覆盖之后——守卫本来会用到的值
    default=30.0,                # 未配置时的内置常量
    clamp=ops_clamp,             # 你的 min/max 夹取（在注入决策之前应用）
    controller=controller,       # 可选的故障门控
    request=request,             # 可选的逐请求标记
)
answer = await asyncio.wait_for(stream_answer(...), budget)  # 真实机制负责失败
```

测试里武装一个注入计划，证明守卫像真超时一样开火：

```python
from guardfault import FaultController, RequestMark
from guardfault.testing import assert_fires_like_real_timeout

def test_answer_guard_fires_like_real():
    def real():
        run_agent(answer_s=0.2)  # 一次真实的小超时

    def mocked():
        ctl = FaultController(enabled=True, env="dev").arm("answer_s", 0.2)
        run_agent(answer_s=8.0, controller=ctl, request=RequestMark(marked=True))

    assert_fires_like_real_timeout(real=real, mocked=mocked)
```

三层门控（controller `enabled` → 环境白名单 → 请求标记）保证武装过的计划
绝不会泄漏进未标记的流量。完整走读见
[`examples/mini_research_agent/`](examples/mini_research_agent/)。

## 假 LLM：真实网关造不出的流量形状

真实网关经常让守卫**没法测**——比如响应头和首个 SSE 帧同包到达，首 token 超时闸
永远不可能触发，而你分不清"守卫坏了"和"流量形状让它够不着"。假服务器按需生产
任意形状：

```bash
$ guardfault mock-llm --shape header-then-silent --first-token-delay 3
$ guardfault mock-llm --shape empty-delta-heartbeat   # 复现"装饰性首token超时"陷阱
$ guardfault mock-llm --shape midstream-stall --stall-seconds 5
```

形状：`healthy` · `header-then-silent` · `empty-delta-heartbeat` ·
`midstream-stall` · `immediate-error`。

## 审计：找出死旋钮

```bash
$ guardfault audit ./configs/
[MEDIUM] prod.yaml :: chat-agent.memory.recall_timeout_s = 0 — timeout key holds 0 — usually 'gate closed' (OFF)...
[MEDIUM] dev.yaml vs prod.yaml :: plan_timeout_s — same key, different values across files...
[HIGH]   prod.json :: answer_timeout_s = true — boolean in a timeout key...
```

审计是**静态表面**检查：它找出可疑的形状，不是运行期的死闸。证明一个旋钮真的会
开火需要武装注入对着运行中的守卫——那是注入器的工作。

## 不做什么

- **不做在线观测**——trace 和看板是 Langfuse 那类工具的活。guardfault 负责
  **验证**，不负责监控。
- **不做网络层混沌**——toxiproxy 们已经占住了那一层。guardfault 挂在
  **守卫**上（进程内的看门狗、预算、死线），代理层够不着这里。
- **不绑框架**——MVP 支持 asyncio + OpenAI 兼容 SSE。框架适配器由 issue 驱动。

## 开发

```bash
$ pip install -e .[dev]
$ pytest tests examples/mini_research_agent
```

## 状态

`0.1.0`——MVP。核心注入器、假服务器与审计均来自生产实践并有完整测试。
路线图：pytest 插件入口、CI 用的 JSON 报告输出、更多流量形状。

MIT 许可。欢迎贡献——尤其是那些能变成新规则或新形状的战报。

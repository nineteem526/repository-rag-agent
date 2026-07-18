# Repository RAG Agent

一个面向 Coding Agent 的本地代码仓库检索组件。它扫描工作区、按结构切分代码、将索引持久化到 SQLite，并通过统一工具接口返回相关文件、符号和行号。

项目使用 Python 标准库实现，默认走本地 TF-IDF，不依赖外部向量数据库，也不需要 API Key。需要语义向量时，可以接入 OpenAI-compatible Embeddings API，自动组合 lexical 与 dense 分数。

## 核心能力

- Python AST 感知切块，Markdown 标题切块，其他文本使用重叠窗口
- SQLite 持久化文件清单、内容哈希、chunk、符号和可选向量
- 按文件哈希执行增量刷新，支持新增、修改、删除和主动失效
- 工作区路径隔离、忽略规则、二进制与大文件过滤
- 本地 TF-IDF + 路径/符号增强，可选 Hybrid Retrieval
- Embedding 异常自动降级到本地检索，并通过失败阈值与冷却窗口执行熔断
- 并发检索信号量、等待超时、查询长度与片段长度限制
- SQLite WAL、busy timeout 与同进程增量刷新互斥
- JSONL 检索事件日志、聚合指标和不记录原始 Query 的哈希追踪
- `semantic_search_repo` 工具 schema 与框架无关的适配器
- 可复现的 Hit@K、MRR、延迟和增量刷新 Benchmark

## 架构

```mermaid
flowchart LR
    A[Repository] --> B[Safe Scanner]
    B --> C[AST / Window Chunker]
    C --> D[(SQLite Index)]
    Q[Agent Query] --> E[Lexical / Hybrid Ranker]
    D --> E
    E --> F[Files + Symbols + Lines]
    F --> G[Agent Tool Adapter]
```

## 快速开始

```powershell
git clone https://github.com/nineteem526/repository-rag-agent.git
cd repository-rag-agent
python -m pip install -e ".[dev]"
repo-rag build --cwd .
repo-rag search "where is incremental refresh implemented" --cwd . --top-k 5
```

也可以不安装脚本入口：

```powershell
python -m repo_rag build --cwd .
python -m repo_rag search "workspace path validation" --cwd .
```

索引默认写入目标仓库的 `.repo-rag/index/repository.db`，该目录应加入目标仓库的 `.gitignore`。

## Benchmark

在项目自身的 8 条代码定位任务上，使用纯本地 lexical retrieval 得到：

| Metric | Result |
| --- | ---: |
| Hit@1 | 62.50% |
| Hit@3 | 100.00% |
| Hit@5 | 100.00% |
| MRR | 0.8125 |
| Average latency | 97.470 ms |
| Full index build | 187.307 ms |
| No-change refresh | 41.055 ms |

运行环境和逐任务结果记录在 [Benchmark 报告](benchmarks/results/repository-retrieval.md)。任务定义和历史报告均从索引中排除，避免答案泄漏。

## Agent 集成

```python
from repo_rag import RepositoryIndex, RepositorySearchTool

index = RepositoryIndex.from_env("/path/to/workspace")
index.build_index()
tool = RepositorySearchTool(index)

payload = tool.execute({
    "query": "where is authentication handled",
    "top_k": 5,
    "path_glob": "src/**/*.py",
})

observability = index.get_observability_snapshot()
```

模型工具定义可以直接使用 `repo_rag.SEMANTIC_SEARCH_TOOL_SCHEMA`。成功响应包含本次检索的状态、耗时、结果数、Query 哈希及降级原因。写文件工具成功后调用 `tool.mark_changed(path)`，下一次检索会只重建受影响文件。

运行时会在索引目录写入 `retrieval-events.jsonl` 和 `retrieval-metrics.json`。前者用于逐请求追踪，后者聚合成功、失败、限流、降级与延迟指标；两者均不保存原始 Query。

## 配置

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `REPO_RAG_INDEX_DIR` | `.repo-rag/index` | 工作区内的索引目录 |
| `REPO_RAG_EMBEDDING_PROVIDER` | `lexical` | `lexical` 或 `openai-compatible` |
| `REPO_RAG_EMBEDDING_API_BASE` | 空 | Embeddings API 地址 |
| `REPO_RAG_EMBEDDING_API_KEY` | 空 | API Key，仅用于请求且不会持久化 |
| `REPO_RAG_EMBEDDING_MODEL` | 空 | Embedding 模型名 |
| `REPO_RAG_HYBRID_ALPHA` | `0.65` | Dense 分数权重 |
| `REPO_RAG_MAX_QUERY_CHARS` | `2000` | 单次 Query 长度上限 |
| `REPO_RAG_MAX_CONCURRENT_SEARCHES` | `4` | 单进程并发检索上限 |
| `REPO_RAG_CONCURRENCY_WAIT_MS` | `2000` | 获取检索槽位的最长等待时间 |
| `REPO_RAG_SQLITE_BUSY_TIMEOUT_MS` | `3000` | SQLite 锁等待时间 |
| `REPO_RAG_REFRESH_MIN_INTERVAL_MS` | `250` | 搜索触发刷新之间的最小间隔 |
| `REPO_RAG_EMBEDDING_FAILURE_THRESHOLD` | `2` | Embedding 连续失败熔断阈值 |
| `REPO_RAG_EMBEDDING_COOLDOWN_SECONDS` | `30` | 熔断后的探测冷却时间 |
| `REPO_RAG_IGNORE` | 空 | 逗号分隔的额外忽略 glob |

配置不完整、调用异常或熔断开启时会安全降级到本地 lexical retrieval。配置示例见 [`.env.example`](.env.example)。

## 验证

```powershell
python -m pytest
python -m ruff check .
python -m repo_rag.benchmark --cwd .
```

最新结果见 [Benchmark 报告](benchmarks/results/repository-retrieval.md)，设计取舍见 [设计文档](docs/design.md)。

当前完整测试套件为 **19 passed、0 failed**，其中包含并发检索、WAL、限流拒绝、Embedding 超时降级、熔断状态和检索元数据测试。

## 边界

- 当前只有 Python 支持 AST 级符号切块，其他语言使用结构化文本窗口。
- 搜索前会校验文件哈希以优先保证新鲜度，超大仓库应改用后台刷新或文件监听。
- 当前并发控制面向单 Python 进程，不等同于跨节点分布式限流。
- JSONL 与指标文件适合本地诊断，生产部署可由日志采集器转发到统一监控平台。
- 这是检索与工具适配组件，不包含模型调用、提示词编排或自动修改代码逻辑。

## License

[MIT](LICENSE)

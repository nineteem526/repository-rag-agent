# Repository RAG Agent

一个面向 Coding Agent 的本地代码仓库检索组件。它扫描工作区、按结构切分代码、将索引持久化到 SQLite，并通过统一工具接口返回相关文件、符号和行号。

项目使用 Python 标准库实现，默认走本地 TF-IDF，不依赖外部向量数据库，也不需要 API Key。需要语义向量时，可以接入 OpenAI-compatible Embeddings API，自动组合 lexical 与 dense 分数。

## 核心能力

- Python AST 感知切块，Markdown 标题切块，其他文本使用重叠窗口
- SQLite 持久化文件清单、内容哈希、chunk、符号和可选向量
- 按文件哈希执行增量刷新，支持新增、修改、删除和主动失效
- 工作区路径隔离、忽略规则、二进制与大文件过滤
- 本地 TF-IDF + 路径/符号增强，可选 Hybrid Retrieval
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
| Hit@1 | 50.00% |
| Hit@3 | 100.00% |
| Hit@5 | 100.00% |
| MRR | 0.7500 |
| Average latency | 67.210 ms |
| Full index build | 47.820 ms |
| No-change refresh | 26.399 ms |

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
```

模型工具定义可以直接使用 `repo_rag.SEMANTIC_SEARCH_TOOL_SCHEMA`。写文件工具成功后调用 `tool.mark_changed(path)`，下一次检索会只重建受影响文件。

## 配置

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `REPO_RAG_INDEX_DIR` | `.repo-rag/index` | 工作区内的索引目录 |
| `REPO_RAG_EMBEDDING_PROVIDER` | `lexical` | `lexical` 或 `openai-compatible` |
| `REPO_RAG_EMBEDDING_API_BASE` | 空 | Embeddings API 地址 |
| `REPO_RAG_EMBEDDING_API_KEY` | 空 | API Key，仅用于请求且不会持久化 |
| `REPO_RAG_EMBEDDING_MODEL` | 空 | Embedding 模型名 |
| `REPO_RAG_HYBRID_ALPHA` | `0.65` | Dense 分数权重 |
| `REPO_RAG_IGNORE` | 空 | 逗号分隔的额外忽略 glob |

配置不完整时会安全降级到本地 lexical retrieval。

## 验证

```powershell
python -m pytest
python -m ruff check .
python -m repo_rag.benchmark --cwd .
```

最新结果见 [Benchmark 报告](benchmarks/results/repository-retrieval.md)，设计取舍见 [设计文档](docs/design.md)。

## 边界

- 当前只有 Python 支持 AST 级符号切块，其他语言使用结构化文本窗口。
- 搜索前会校验文件哈希以优先保证新鲜度，超大仓库应改用后台刷新或文件监听。
- 这是检索与工具适配组件，不包含模型调用、提示词编排或自动修改代码逻辑。

## License

[MIT](LICENSE)

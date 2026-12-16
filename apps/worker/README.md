# Worker 预留（历史占位目录）

当前全部源码入口位于 `src/ai_quant_assistant/`。后台异步任务由进程内统一调度器
`ai_quant_assistant.api.task_dispatcher:UnifiedTaskDispatcher` 与各受限执行器协同运行；
后续若需拆出独立 Worker 进程，可沿用相同的 `operation_task` 租约、`run_id` 与快照语义。

